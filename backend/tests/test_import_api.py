"""
Stage 4 tests — bulk import endpoint + preflight validation.

Coverage:
  - POST /import/upload with synthetic_tiny CSVs → 200, correct imported
    counts, preflight is_valid=True.
  - POST /import/upload with a deliberately broken CSV set → 200,
    preflight.errors non-empty and each error names the offending row.
  - GET /courses after a clean import → at least 5 results.
  - GET /validate after a clean import → is_valid=True; after a broken
    import → is_valid=False.
"""
import uuid
from pathlib import Path

import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

DATA_DIR = Path(__file__).parent.parent.parent / "data"
TINY = DATA_DIR / "synthetic_tiny"
MEDIUM = DATA_DIR / "synthetic_medium"

_DEMO_USERS = {
    "superadmin": ("admin@demo.edu", "admin1234"),
    "dept_admin": ("dept@demo.edu", "dept1234"),
    "viewer": ("view@demo.edu", "view1234"),
}


# ---------------------------------------------------------------------------
# Shared fixtures / helpers
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture
async def seeded(client: AsyncClient, db_session: AsyncSession):
    resp = await client.post("/api/v1/admin/seed")
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _token(client: AsyncClient, role: str, tenant: str = "demo") -> str:
    email, password = _DEMO_USERS[role]
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
        headers={"X-Tenant-Slug": tenant},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


def _auth_headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _dataset_files(base: Path) -> dict:
    """Build the multipart 'files' payload from a synthetic dataset dir."""
    files = {}
    for field in ("courses", "rooms", "instructors", "timeslots", "sections", "enrollments"):
        path = base / f"{field}.csv"
        files[field] = (f"{field}.csv", path.read_bytes(), "text/csv")
    return files


def _tiny_files() -> dict:
    return _dataset_files(TINY)


def _broken_files() -> tuple[dict, dict]:
    """
    A deliberately broken CSV set:
      - one room with a missing capacity
      - one section referencing a non-existent instructor
    Everything else mirrors synthetic_tiny so the rest of the graph
    (courses, other sections) stays coherent.

    Returns (files, ids) so callers can assert error messages name the
    exact offending rows.
    """
    # SQLite gives NUMERIC affinity to the UUID column type (its name
    # doesn't match SQLite's CHAR/INT/REAL affinity keywords), so an
    # all-digit hex string like "11111111-...-1111" round-trips through
    # storage as a float and corrupts the id. Use real uuid4() values
    # (which reliably include a-f hex digits) to avoid that in tests.
    ids = {
        "course_id": str(uuid.uuid4()),
        "room_id": str(uuid.uuid4()),
        "instructor_id": str(uuid.uuid4()),
        "section_id": str(uuid.uuid4()),
        "missing_instructor_id": str(uuid.uuid4()),
    }

    courses_csv = (
        "id,tenant_id,code,title,credit_hours\n"
        f"{ids['course_id']},t,CSC101,Intro to CS,3\n"
    )
    rooms_csv = (
        "id,tenant_id,code,capacity,equipment,building\n"
        f"{ids['room_id']},t,R101,,,\n"  # missing capacity
    )
    instructors_csv = (
        "id,tenant_id,name,email,available_slot_ids,preferred_slot_ids\n"
        f"{ids['instructor_id']},t,Prof. Alice,alice@uni.edu,1;2,1\n"
    )
    sections_csv = (
        "id,tenant_id,course_id,instructor_id,enrollment_count,requires_equipment\n"
        f"{ids['section_id']},t,{ids['course_id']},{ids['missing_instructor_id']},10,\n"
    )
    files = {
        "courses": ("courses.csv", courses_csv.encode(), "text/csv"),
        "rooms": ("rooms.csv", rooms_csv.encode(), "text/csv"),
        "instructors": ("instructors.csv", instructors_csv.encode(), "text/csv"),
        "sections": ("sections.csv", sections_csv.encode(), "text/csv"),
    }
    return files, ids


# ---------------------------------------------------------------------------
# Clean import
# ---------------------------------------------------------------------------

async def test_import_tiny_dataset_succeeds(client: AsyncClient, seeded):
    token = await _token(client, "dept_admin")
    resp = await client.post(
        "/api/v1/import/upload",
        files=_tiny_files(),
        headers=_auth_headers(token),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert body["imported"]["courses"] == 5
    assert body["imported"]["rooms"] == 3
    assert body["imported"]["instructors"] == 3
    assert body["imported"]["sections"] == 5
    assert body["imported"]["enrollments"] > 0

    assert body["preflight"]["is_valid"] is True
    assert body["preflight"]["errors"] == []


async def test_import_tiny_then_courses_listed(client: AsyncClient, seeded):
    token = await _token(client, "dept_admin")
    resp = await client.post(
        "/api/v1/import/upload",
        files=_tiny_files(),
        headers=_auth_headers(token),
    )
    assert resp.status_code == 200, resp.text

    resp = await client.get("/api/v1/courses", headers=_auth_headers(token))
    assert resp.status_code == 200, resp.text
    assert len(resp.json()) >= 5


async def test_validate_after_clean_import_is_valid(client: AsyncClient, seeded):
    token = await _token(client, "dept_admin")
    resp = await client.post(
        "/api/v1/import/upload",
        files=_tiny_files(),
        headers=_auth_headers(token),
    )
    assert resp.status_code == 200, resp.text

    resp = await client.get("/api/v1/validate", headers=_auth_headers(token))
    assert resp.status_code == 200, resp.text
    assert resp.json()["is_valid"] is True


# ---------------------------------------------------------------------------
# Medium dataset (acceptance criterion: 60+ sections, clean preflight)
# ---------------------------------------------------------------------------

async def test_import_medium_dataset_60_plus_sections_clean(client: AsyncClient, seeded):
    token = await _token(client, "dept_admin")
    resp = await client.post(
        "/api/v1/import/upload",
        files=_dataset_files(MEDIUM),
        headers=_auth_headers(token),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert body["imported"]["sections"] >= 60
    assert body["preflight"]["is_valid"] is True
    assert body["preflight"]["errors"] == []


# ---------------------------------------------------------------------------
# Broken import
# ---------------------------------------------------------------------------

async def test_import_broken_dataset_returns_200_with_errors(client: AsyncClient, seeded):
    token = await _token(client, "dept_admin")
    files, ids = _broken_files()
    resp = await client.post(
        "/api/v1/import/upload",
        files=files,
        headers=_auth_headers(token),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert body["preflight"]["is_valid"] is False
    errors = body["preflight"]["errors"]
    assert len(errors) > 0

    # Each error should name the offending row.
    joined = " | ".join(errors)
    assert ids["room_id"] in joined  # room with missing capacity
    assert ids["section_id"] in joined  # section w/ non-existent instructor


async def test_validate_after_broken_import_is_invalid(client: AsyncClient, seeded):
    token = await _token(client, "dept_admin")
    files, _ids = _broken_files()
    resp = await client.post(
        "/api/v1/import/upload",
        files=files,
        headers=_auth_headers(token),
    )
    assert resp.status_code == 200, resp.text

    resp = await client.get("/api/v1/validate", headers=_auth_headers(token))
    assert resp.status_code == 200, resp.text
    assert resp.json()["is_valid"] is False
    assert len(resp.json()["errors"]) > 0


# ---------------------------------------------------------------------------
# RBAC on the import endpoint itself
# ---------------------------------------------------------------------------

async def test_viewer_cannot_import(client: AsyncClient, seeded):
    token = await _token(client, "viewer")
    resp = await client.post(
        "/api/v1/import/upload",
        files=_tiny_files(),
        headers=_auth_headers(token),
    )
    assert resp.status_code == 403
