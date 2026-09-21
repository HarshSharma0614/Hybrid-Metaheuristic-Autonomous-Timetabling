"""
Stage 14 tests -- the analytics API (room utilization, faculty load,
gap-hours trend).

DB strategy
-----------
Same shared-storage approach as test_job_pipeline.py / test_schedule_api.py:
solve_timetable_bg() runs on its own *synchronous* SQLAlchemy session, so
to exercise the real pipeline end-to-end (import -> solve -> then query the
analytics API against those very rows) this file points both an async
engine (API layer) and a sync engine (the function, called directly --
never via a real BackgroundTasks run) at one shared temp-file SQLite
database.
"""
import os
import tempfile
from pathlib import Path

import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.api.v1 import jobs as jobs_module
from app.core.deps import get_db
from app.db.base import Base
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


def _solve_body() -> dict:
    return {"penalty_weights": {}, "time_limit_seconds": 30}


async def _run_one_solve(ac: AsyncClient, token: str) -> str:
    """Enqueue + directly run one solve job. Returns the winning
    ScheduleVersion id (also the id the job.completed audit entry points
    at)."""
    resp = await ac.post("/api/v1/jobs/solve", json=_solve_body(), headers=_auth_headers(token))
    assert resp.status_code == 200, resp.text
    job_id = resp.json()["id"]

    solver_tasks.solve_timetable_bg(job_id)

    resp = await ac.get(f"/api/v1/jobs/{job_id}", headers=_auth_headers(token))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "done", body.get("error_message")
    result_version_id = body["result_schedule_id"]
    assert result_version_id is not None
    return result_version_id


# ---------------------------------------------------------------------------
# Shared-storage fixture (see test_job_pipeline.py for the rationale)
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture
async def analytics_api_client(monkeypatch):
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.remove(db_path)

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
async def solved_schedule(analytics_api_client):
    """Seed the demo tenant, import synthetic_tiny, run one solve directly,
    and return (dept_admin_token, schedule_version_id)."""
    ac, _sync_sessionmaker = analytics_api_client
    resp = await ac.post("/api/v1/admin/seed")
    assert resp.status_code == 201, resp.text

    token = await _token(ac, "dept_admin")
    resp = await ac.post(
        "/api/v1/import/upload", files=_tiny_files(), headers=_auth_headers(token)
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["preflight"]["is_valid"] is True

    version_id = await _run_one_solve(ac, token)
    return token, version_id


# ---------------------------------------------------------------------------
# 1. GET /analytics/room-utilization
# ---------------------------------------------------------------------------

async def test_room_utilization(analytics_api_client, solved_schedule):
    ac, _ = analytics_api_client
    token, version_id = solved_schedule

    resp = await ac.get(
        "/api/v1/analytics/room-utilization",
        params={"schedule_version_id": version_id},
        headers=_auth_headers(token),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert isinstance(body, list)
    assert len(body) > 0
    for row in body:
        assert 0.0 <= row["utilization_pct"] <= 100.0
        assert row["assigned_count"] <= row["total_slots"]
        assert "room_code" in row


async def test_room_utilization_viewer_can_read(analytics_api_client, solved_schedule):
    """Any authenticated role -- viewer included -- can read analytics."""
    ac, _ = analytics_api_client
    _dept_token, version_id = solved_schedule
    viewer_token = await _token(ac, "viewer")

    resp = await ac.get(
        "/api/v1/analytics/room-utilization",
        params={"schedule_version_id": version_id},
        headers=_auth_headers(viewer_token),
    )
    assert resp.status_code == 200, resp.text


async def test_room_utilization_unknown_version_404(analytics_api_client, solved_schedule):
    ac, _ = analytics_api_client
    token, _version_id = solved_schedule

    resp = await ac.get(
        "/api/v1/analytics/room-utilization",
        params={"schedule_version_id": "00000000-0000-0000-0000-000000000000"},
        headers=_auth_headers(token),
    )
    assert resp.status_code == 404, resp.text


# ---------------------------------------------------------------------------
# 2. GET /analytics/faculty-load
# ---------------------------------------------------------------------------

async def test_faculty_load(analytics_api_client, solved_schedule):
    ac, _ = analytics_api_client
    token, version_id = solved_schedule

    resp = await ac.get(
        "/api/v1/analytics/faculty-load",
        params={"schedule_version_id": version_id},
        headers=_auth_headers(token),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert isinstance(body, list)
    assert len(body) > 0
    for row in body:
        assert row["scheduled_hours"] > 0
        assert row["section_count"] > 0
        assert row["instructor_name"] != "" or row["instructor_id"] is not None


# ---------------------------------------------------------------------------
# 3. GET /analytics/gap-hours-trend
# ---------------------------------------------------------------------------

async def test_gap_hours_trend_with_one_version_is_not_an_error(
    analytics_api_client, solved_schedule
):
    ac, _ = analytics_api_client
    token, _version_id = solved_schedule

    resp = await ac.get(
        "/api/v1/analytics/gap-hours-trend", headers=_auth_headers(token)
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert isinstance(body, list)
    assert len(body) in (0, 1)


async def test_gap_hours_trend_with_two_versions_has_two_entries(
    analytics_api_client, solved_schedule
):
    ac, _ = analytics_api_client
    token, first_version_id = solved_schedule

    second_version_id = await _run_one_solve(ac, token)
    assert second_version_id != first_version_id

    resp = await ac.get(
        "/api/v1/analytics/gap-hours-trend", headers=_auth_headers(token)
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert isinstance(body, list)
    assert len(body) == 2

    returned_ids = {row["schedule_version_id"] for row in body}
    assert returned_ids == {first_version_id, second_version_id}

    # sorted by created_at ascending
    assert body[0]["created_at"] <= body[1]["created_at"]
    for row in body:
        assert row["avg_gap_hours"] >= 0.0
