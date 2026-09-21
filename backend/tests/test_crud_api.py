"""
Stage 4 tests — CRUD API routes.

Coverage:
  - Create, read, update, delete for courses and rooms via the API.
  - A viewer token cannot POST /courses (403).
  - A dept_admin token can.
"""
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

_DEMO_USERS = {
    "superadmin": ("admin@demo.edu", "admin1234"),
    "dept_admin": ("dept@demo.edu", "dept1234"),
    "viewer": ("view@demo.edu", "view1234"),
}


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


# ---------------------------------------------------------------------------
# Courses: full CRUD lifecycle
# ---------------------------------------------------------------------------

async def test_course_crud_lifecycle(client: AsyncClient, seeded):
    token = await _token(client, "dept_admin")
    headers = _auth_headers(token)

    # Create
    resp = await client.post(
        "/api/v1/courses",
        json={"code": "CSC999", "title": "Test Course", "credit_hours": 4},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    course = resp.json()
    course_id = course["id"]
    assert course["code"] == "CSC999"
    assert course["title"] == "Test Course"

    # Read one
    resp = await client.get(f"/api/v1/courses/{course_id}", headers=headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["id"] == course_id

    # List (paginated)
    resp = await client.get("/api/v1/courses?skip=0&limit=50", headers=headers)
    assert resp.status_code == 200, resp.text
    assert any(c["id"] == course_id for c in resp.json())

    # Update
    resp = await client.put(
        f"/api/v1/courses/{course_id}",
        json={"code": "CSC999", "title": "Updated Title", "credit_hours": 3},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["title"] == "Updated Title"
    assert resp.json()["credit_hours"] == 3

    # Delete
    resp = await client.delete(f"/api/v1/courses/{course_id}", headers=headers)
    assert resp.status_code == 204, resp.text

    # Confirm gone
    resp = await client.get(f"/api/v1/courses/{course_id}", headers=headers)
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Rooms: full CRUD lifecycle
# ---------------------------------------------------------------------------

async def test_room_crud_lifecycle(client: AsyncClient, seeded):
    token = await _token(client, "dept_admin")
    headers = _auth_headers(token)

    resp = await client.post(
        "/api/v1/rooms",
        json={"code": "R999", "capacity": 40, "equipment": ["lab"], "building": "West"},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    room = resp.json()
    room_id = room["id"]
    assert room["capacity"] == 40
    assert room["equipment"] == ["lab"]

    resp = await client.get(f"/api/v1/rooms/{room_id}", headers=headers)
    assert resp.status_code == 200, resp.text

    resp = await client.put(
        f"/api/v1/rooms/{room_id}",
        json={"code": "R999", "capacity": 55, "equipment": ["lab", "projector"], "building": "West"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["capacity"] == 55
    assert resp.json()["equipment"] == ["lab", "projector"]

    resp = await client.delete(f"/api/v1/rooms/{room_id}", headers=headers)
    assert resp.status_code == 204, resp.text

    resp = await client.get(f"/api/v1/rooms/{room_id}", headers=headers)
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# RBAC
# ---------------------------------------------------------------------------

async def test_viewer_cannot_create_course(client: AsyncClient, seeded):
    token = await _token(client, "viewer")
    resp = await client.post(
        "/api/v1/courses",
        json={"code": "CSC888", "title": "Viewer Cannot Make This", "credit_hours": 3},
        headers=_auth_headers(token),
    )
    assert resp.status_code == 403


async def test_dept_admin_can_create_course(client: AsyncClient, seeded):
    token = await _token(client, "dept_admin")
    resp = await client.post(
        "/api/v1/courses",
        json={"code": "CSC887", "title": "Dept Admin Can Make This", "credit_hours": 3},
        headers=_auth_headers(token),
    )
    assert resp.status_code == 201, resp.text


async def test_viewer_can_read_courses(client: AsyncClient, seeded):
    token = await _token(client, "viewer")
    resp = await client.get("/api/v1/courses", headers=_auth_headers(token))
    assert resp.status_code == 200, resp.text


async def test_viewer_cannot_delete_room(client: AsyncClient, seeded):
    admin_token = await _token(client, "dept_admin")
    resp = await client.post(
        "/api/v1/rooms",
        json={"code": "R887", "capacity": 20, "equipment": [], "building": "East"},
        headers=_auth_headers(admin_token),
    )
    assert resp.status_code == 201, resp.text
    room_id = resp.json()["id"]

    viewer_token = await _token(client, "viewer")
    resp = await client.delete(f"/api/v1/rooms/{room_id}", headers=_auth_headers(viewer_token))
    assert resp.status_code == 403
