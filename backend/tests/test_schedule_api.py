"""
Stage 8 tests -- schedule management API (list/get/publish/archive), Excel
export, and the read-only audit trail endpoint.

DB strategy
-----------
Same shared-storage approach as test_job_pipeline.py: solve_timetable_bg()
runs on its own *synchronous* SQLAlchemy session, so to exercise the real
pipeline end-to-end (import -> solve -> then query the schedule API against
those very rows) this file points both an async engine (API layer) and a
sync engine (the function, called directly -- never via a real
BackgroundTasks run) at one shared temp-file SQLite database.
"""
import io
import os
import tempfile
import uuid
from pathlib import Path

import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.api.v1 import jobs as jobs_module
from app.core.deps import get_db
from app.db.base import Base
from app.db.models import ScheduleVersion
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
# Shared-storage fixture (see test_job_pipeline.py for the rationale)
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture
async def schedule_api_client(monkeypatch):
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
async def solved_schedule(schedule_api_client):
    """Seed the demo tenant, import synthetic_tiny, run the full solve
    pipeline directly, and return (dept_admin_token, schedule_id)."""
    ac, _sync_sessionmaker = schedule_api_client
    resp = await ac.post("/api/v1/admin/seed")
    assert resp.status_code == 201, resp.text

    token = await _token(ac, "dept_admin")
    resp = await ac.post(
        "/api/v1/import/upload", files=_tiny_files(), headers=_auth_headers(token)
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["preflight"]["is_valid"] is True

    resp = await ac.post(
        "/api/v1/jobs/solve",
        json={"penalty_weights": {}, "time_limit_seconds": 30},
        headers=_auth_headers(token),
    )
    assert resp.status_code == 200, resp.text
    job_id = resp.json()["id"]

    solver_tasks.solve_timetable_bg(job_id)

    resp = await ac.get(f"/api/v1/jobs/{job_id}", headers=_auth_headers(token))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "done", body.get("error_message")
    result_version_id = body["result_schedule_id"]
    assert result_version_id is not None

    # job.result_schedule_id actually points at the winning ScheduleVersion,
    # not the parent Schedule -- resolve the real Schedule id from it.
    with _sync_sessionmaker() as sync_db:
        version = sync_db.get(ScheduleVersion, uuid.UUID(result_version_id))
        assert version is not None
        schedule_id = str(version.schedule_id)

    return token, schedule_id


# ---------------------------------------------------------------------------
# 1. GET /schedules -> list contains at least one schedule
# ---------------------------------------------------------------------------

async def test_list_schedules(schedule_api_client, solved_schedule):
    ac, _ = schedule_api_client
    token, _schedule_id = solved_schedule

    resp = await ac.get("/api/v1/schedules", headers=_auth_headers(token))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert isinstance(body, list)
    assert len(body) >= 1


# ---------------------------------------------------------------------------
# 2. GET /schedules/{id} -> assignments + soft_penalty
# ---------------------------------------------------------------------------

async def test_get_schedule_detail(schedule_api_client, solved_schedule):
    ac, _ = schedule_api_client
    token, schedule_id = solved_schedule

    resp = await ac.get(f"/api/v1/schedules/{schedule_id}", headers=_auth_headers(token))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["id"] == schedule_id
    assert body["latest_version"] is not None
    assert isinstance(body["latest_version"]["assignments"], list)
    assert len(body["latest_version"]["assignments"]) > 0
    assert body["latest_version"]["soft_penalty"] is not None


# ---------------------------------------------------------------------------
# 3. GET /schedules/{id}/versions -> at least 1 version
# ---------------------------------------------------------------------------

async def test_list_schedule_versions(schedule_api_client, solved_schedule):
    ac, _ = schedule_api_client
    token, schedule_id = solved_schedule

    resp = await ac.get(
        f"/api/v1/schedules/{schedule_id}/versions", headers=_auth_headers(token)
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert len(body) >= 1
    assert body[0]["version_number"] == 1


# ---------------------------------------------------------------------------
# 4. POST /schedules/{id}/publish -> status becomes published + audit entry
# ---------------------------------------------------------------------------

async def test_publish_schedule_writes_audit_log(schedule_api_client, solved_schedule):
    ac, _ = schedule_api_client
    token, schedule_id = solved_schedule

    resp = await ac.post(
        f"/api/v1/schedules/{schedule_id}/publish", headers=_auth_headers(token)
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "published"

    resp = await ac.get(
        "/api/v1/audit",
        params={"entity_type": "schedule", "entity_id": schedule_id},
        headers=_auth_headers(token),
    )
    assert resp.status_code == 200, resp.text
    entries = resp.json()
    assert any(e["action"] == "schedule.published" for e in entries)


# ---------------------------------------------------------------------------
# 5. GET /schedules/{id}/export -> valid .xlsx with a Timetable sheet
# ---------------------------------------------------------------------------

async def test_export_schedule_produces_valid_xlsx(schedule_api_client, solved_schedule):
    ac, _ = schedule_api_client
    token, schedule_id = solved_schedule

    resp = await ac.get(
        f"/api/v1/schedules/{schedule_id}/export", headers=_auth_headers(token)
    )
    assert resp.status_code == 200, resp.text
    assert (
        resp.headers["content-type"]
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert f"timetable_{schedule_id}.xlsx" in resp.headers["content-disposition"]

    wb = load_workbook(io.BytesIO(resp.content))
    assert "Timetable" in wb.sheetnames
    ws = wb["Timetable"]
    header_row = [cell.value for cell in next(ws.iter_rows(min_row=1, max_row=1))]
    assert header_row == [
        "Day", "Start", "End", "Course Code", "Section ID", "Instructor", "Room", "Enrollment",
    ]
    assert ws.max_row > 1  # at least one data row beyond the header


# ---------------------------------------------------------------------------
# 6. GET /audit?entity_type=schedule -> at least one schedule.published entry
# ---------------------------------------------------------------------------

async def test_audit_filtered_by_entity_type(schedule_api_client, solved_schedule):
    ac, _ = schedule_api_client
    token, schedule_id = solved_schedule

    await ac.post(f"/api/v1/schedules/{schedule_id}/publish", headers=_auth_headers(token))

    resp = await ac.get(
        "/api/v1/audit", params={"entity_type": "schedule"}, headers=_auth_headers(token)
    )
    assert resp.status_code == 200, resp.text
    entries = resp.json()
    assert len(entries) >= 1
    assert all(e["entity_type"] == "schedule" for e in entries)
    assert any(e["action"] == "schedule.published" for e in entries)


# ---------------------------------------------------------------------------
# 7. RBAC: viewer can read audit but cannot publish a schedule
# ---------------------------------------------------------------------------

async def test_viewer_can_read_audit_but_not_publish(schedule_api_client, solved_schedule):
    ac, _ = schedule_api_client
    _dept_token, schedule_id = solved_schedule
    viewer_token = await _token(ac, "viewer")

    resp = await ac.get("/api/v1/audit", headers=_auth_headers(viewer_token))
    assert resp.status_code == 200, resp.text

    resp = await ac.post(
        f"/api/v1/schedules/{schedule_id}/publish", headers=_auth_headers(viewer_token)
    )
    assert resp.status_code == 403
