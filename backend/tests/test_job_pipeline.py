"""
Stage 7 tests -- the async job pipeline (FastAPI BackgroundTasks edition):
enqueue, poll, cancel, and solve_timetable_bg() run directly.

DB strategy
-----------
solve_timetable_bg() opens its own *synchronous* SQLAlchemy session
(BackgroundTasks run in a worker thread) -- completely separate from the
app's async engine used by every other route. To exercise the real
pipeline end-to-end (import via the async API, then run the function
against those very rows) this file points BOTH an async engine and a sync
engine at one shared temp-file SQLite database, unlike the rollback-per-test
in-memory DB in the top-level conftest (which only a single connection can
ever see). ``solver_tasks.SyncSessionLocal`` is monkeypatched to the sync
sessionmaker so the function never touches the real ``settings.DATABASE_URL``.

No broker, no worker
---------------------
There is no Celery broker and no Redis. POST /jobs/solve hands the real
solve/resolve functions to ``BackgroundTasks.add_task`` -- and because
httpx's in-process ASGI transport awaits a request's background tasks
before returning the response (unlike a real socket-based ASGI server,
where the response bytes reach the client before the background task
runs), the functions bound into ``app.api.v1.jobs`` are monkeypatched to
no-ops for the HTTP-contract tests below, exactly as ``apply_async`` used
to be stubbed for the Celery version. This tests the HTTP contract
(enqueue, poll, cancel) and the task body separately, calling
``solve_timetable_bg`` directly wherever a test needs the real pipeline to
have actually run.
"""
import os
import tempfile
import time
import uuid
from pathlib import Path

import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.api.v1 import jobs as jobs_module
from app.core.deps import get_db
from app.db.base import Base
from app.db.models import AuditLog, Room, ScheduleJob, ScheduleVersion
from app.main import app
from app.tasks import solver_tasks

DATA_DIR = Path(__file__).parent.parent.parent / "data"
TINY = DATA_DIR / "synthetic_tiny"

_DEMO_USERS = {
    "superadmin": ("admin@demo.edu", "admin1234"),
    "dept_admin": ("dept@demo.edu", "dept1234"),
    "viewer": ("view@demo.edu", "view1234"),
}


def _tiny_files() -> dict:
    files = {}
    for field in ("courses", "rooms", "instructors", "timeslots", "sections", "enrollments"):
        path = TINY / f"{field}.csv"
        files[field] = (f"{field}.csv", path.read_bytes(), "text/csv")
    return files


def _auth_headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def _token(client: AsyncClient, role: str, tenant: str = "demo") -> str:
    email, password = _DEMO_USERS[role]
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
        headers={"X-Tenant-Slug": tenant},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


# ---------------------------------------------------------------------------
# Shared-storage fixture: one temp-file SQLite DB, an async engine for the
# API layer and a sync engine for the background task, both pointed at it,
# so the task-under-test sees exactly what the API wrote.
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture
async def job_pipeline_client(monkeypatch):
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.remove(db_path)  # let SQLAlchemy create it fresh on first connect

    sync_engine = create_engine(
        f"sqlite:///{db_path}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(sync_engine)
    SyncTestSessionLocal = sessionmaker(bind=sync_engine, expire_on_commit=False)

    async_engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}", connect_args={"check_same_thread": False}
    )
    AsyncTestSessionLocal = async_sessionmaker(
        async_engine, class_=AsyncSession, expire_on_commit=False
    )

    async def _override_get_db():
        async with AsyncTestSessionLocal() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db

    monkeypatch.setattr(solver_tasks, "SyncSessionLocal", SyncTestSessionLocal)

    # No real background execution during HTTP-contract tests: stub the two
    # names app.api.v1.jobs calls background_tasks.add_task with, so
    # POST /jobs/solve and POST /jobs/resolve return fast without actually
    # running CP-SAT/SA-Tabu. Tests that need the real pipeline call
    # solver_tasks.solve_timetable_bg(job_id) directly instead.
    monkeypatch.setattr(jobs_module, "solve_timetable_bg", lambda job_id: None)
    monkeypatch.setattr(jobs_module, "resolve_timetable_bg", lambda job_id: None)

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as ac:
            yield ac, SyncTestSessionLocal
    finally:
        app.dependency_overrides.clear()
        await async_engine.dispose()
        sync_engine.dispose()
        if os.path.exists(db_path):
            os.remove(db_path)


@pytest_asyncio.fixture
async def seeded_tiny(job_pipeline_client):
    """Seed the demo tenant and import synthetic_tiny into the shared DB."""
    ac, _sync_sessionmaker = job_pipeline_client
    resp = await ac.post("/api/v1/admin/seed")
    assert resp.status_code == 201, resp.text

    token = await _token(ac, "dept_admin")
    resp = await ac.post(
        "/api/v1/import/upload", files=_tiny_files(), headers=_auth_headers(token)
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["preflight"]["is_valid"] is True
    return token


def _solve_body() -> dict:
    return {"penalty_weights": {}, "time_limit_seconds": 30}


# ---------------------------------------------------------------------------
# 1. POST /jobs/solve enqueues quickly and returns "queued"
# ---------------------------------------------------------------------------

async def test_enqueue_solve_returns_queued_fast(job_pipeline_client, seeded_tiny):
    ac, _ = job_pipeline_client
    token = seeded_tiny

    start = time.monotonic()
    resp = await ac.post(
        "/api/v1/jobs/solve", json=_solve_body(), headers=_auth_headers(token)
    )
    elapsed = time.monotonic() - start

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "queued"
    assert "id" in body
    assert elapsed < 0.2, f"POST /jobs/solve took {elapsed:.3f}s, must be < 200ms"


# ---------------------------------------------------------------------------
# 2. Direct call to solve_timetable_bg() runs the full pipeline
# ---------------------------------------------------------------------------

async def test_solve_timetable_direct_call_completes_pipeline(job_pipeline_client, seeded_tiny):
    ac, SyncTestSessionLocal = job_pipeline_client
    token = seeded_tiny

    resp = await ac.post(
        "/api/v1/jobs/solve", json=_solve_body(), headers=_auth_headers(token)
    )
    assert resp.status_code == 200, resp.text
    job_id = resp.json()["id"]

    # Directly call solve_timetable_bg(job_id) using a test sync DB session
    # -- call the function directly, never via a real BackgroundTasks run.
    solver_tasks.solve_timetable_bg(job_id)

    with SyncTestSessionLocal() as sync_db:
        job = sync_db.get(ScheduleJob, uuid.UUID(job_id))
        assert job.status == "done", job.error_message
        assert job.result_schedule_id is not None

        version = sync_db.get(ScheduleVersion, job.result_schedule_id)
        assert version is not None
        assert version.hard_violations == 0

        audit_rows = (
            sync_db.execute(select(AuditLog).where(AuditLog.action == "job.completed"))
            .scalars()
            .all()
        )
        assert len(audit_rows) == 1
        assert audit_rows[0].entity_id == job_id
        assert audit_rows[0].new_value["result_schedule_id"] == str(version.id)

    # GET /jobs/{id} reflects the completed state.
    resp = await ac.get(f"/api/v1/jobs/{job_id}", headers=_auth_headers(token))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "done"
    assert body["result_schedule_id"] is not None


# ---------------------------------------------------------------------------
# 3. DELETE /jobs/{id} cancels a queued job; can't cancel a finished one
# ---------------------------------------------------------------------------

async def test_cancel_queued_job(job_pipeline_client, seeded_tiny):
    ac, _ = job_pipeline_client
    token = seeded_tiny

    resp = await ac.post(
        "/api/v1/jobs/solve", json=_solve_body(), headers=_auth_headers(token)
    )
    assert resp.status_code == 200, resp.text
    job_id = resp.json()["id"]

    resp = await ac.delete(f"/api/v1/jobs/{job_id}", headers=_auth_headers(token))
    assert resp.status_code == 204, resp.text

    resp = await ac.get(f"/api/v1/jobs/{job_id}", headers=_auth_headers(token))
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "cancelled"


async def test_cancel_already_done_job_conflicts(job_pipeline_client, seeded_tiny):
    ac, SyncTestSessionLocal = job_pipeline_client
    token = seeded_tiny

    resp = await ac.post(
        "/api/v1/jobs/solve", json=_solve_body(), headers=_auth_headers(token)
    )
    job_id = resp.json()["id"]
    solver_tasks.solve_timetable_bg(job_id)

    resp = await ac.delete(f"/api/v1/jobs/{job_id}", headers=_auth_headers(token))
    assert resp.status_code == 409, resp.text


# ---------------------------------------------------------------------------
# 4. Preflight block: broken data never reaches the solver
# ---------------------------------------------------------------------------

async def test_solve_blocked_by_preflight_on_broken_data(job_pipeline_client, seeded_tiny):
    ac, SyncTestSessionLocal = job_pipeline_client
    token = seeded_tiny

    # Break the tenant's data directly against the shared DB: with every
    # room gone, the section requiring "lab" equipment can never be hosted.
    with SyncTestSessionLocal() as sync_db:
        sync_db.query(Room).delete()
        sync_db.commit()

    resp = await ac.post(
        "/api/v1/jobs/solve", json=_solve_body(), headers=_auth_headers(token)
    )
    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert body["detail"]["is_valid"] is False
    assert len(body["detail"]["errors"]) > 0

    # No job should have been created at all.
    with SyncTestSessionLocal() as sync_db:
        count = len(sync_db.execute(select(ScheduleJob)).scalars().all())
        assert count == 0


# ---------------------------------------------------------------------------
# 5. RBAC: a viewer cannot enqueue or cancel a solve
# ---------------------------------------------------------------------------

async def test_viewer_cannot_enqueue_solve(job_pipeline_client, seeded_tiny):
    ac, _ = job_pipeline_client
    token = await _token(ac, "viewer")

    resp = await ac.post(
        "/api/v1/jobs/solve", json=_solve_body(), headers=_auth_headers(token)
    )
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# 6. Stage 15: rate limiting on POST /jobs/solve (5/minute per client IP)
# ---------------------------------------------------------------------------

async def test_solve_rate_limited_after_five_calls_per_minute(job_pipeline_client, seeded_tiny):
    """The 6th POST /jobs/solve from the same client within a minute gets
    429 with the configured error message; the first 5 go through normally."""
    ac, _ = job_pipeline_client
    token = seeded_tiny

    for i in range(5):
        resp = await ac.post(
            "/api/v1/jobs/solve", json=_solve_body(), headers=_auth_headers(token)
        )
        assert resp.status_code == 200, f"call {i + 1} unexpectedly failed: {resp.text}"

    resp = await ac.post(
        "/api/v1/jobs/solve", json=_solve_body(), headers=_auth_headers(token)
    )
    assert resp.status_code == 429, resp.text
    assert resp.json() == {"detail": "Rate limit exceeded. Please wait before retrying."}
