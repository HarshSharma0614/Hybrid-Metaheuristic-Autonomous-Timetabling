"""
Stage 3 auth tests.

Coverage:
  - Unit: hash_password / verify_password
  - Unit: create_access_token / decode_access_token (happy + expired + invalid)
  - HTTP: POST /admin/seed
  - HTTP: POST /auth/login (success, wrong password, wrong tenant)
  - HTTP: GET  /auth/me   (valid + invalid token)
  - HTTP: POST /auth/refresh (rotate)
  - HTTP: POST /auth/logout + verify refresh invalidated
  - RBAC: require_role enforcement (403 / 200)
  - Multi-tenancy: cross-tenant user lookup returns 401
"""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from fastapi import FastAPI, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import (
    hash_password,
    verify_password,
    create_access_token,
    decode_access_token,
    create_refresh_token,
    store_refresh_token,
    consume_refresh_token,
)
from app.core.config import settings
from app.core.deps import get_current_user, get_db, require_role
from app.db.models import Tenant, User


# ===========================================================================
# Unit tests — no DB needed
# ===========================================================================

class TestPasswordHashing:
    def test_round_trip(self):
        h = hash_password("s3cr3t!")
        assert verify_password("s3cr3t!", h)

    def test_wrong_password(self):
        h = hash_password("correct")
        assert not verify_password("wrong", h)

    def test_hashes_differ(self):
        # bcrypt produces unique salts each call
        assert hash_password("same") != hash_password("same")


class TestJWT:
    def test_create_and_decode(self):
        data = {
            "sub": "a@b.com",
            "user_id": str(uuid.uuid4()),
            "tenant_id": str(uuid.uuid4()),
            "role": "superadmin",
        }
        token = create_access_token(data)
        payload = decode_access_token(token)
        assert payload["sub"] == data["sub"]
        assert payload["user_id"] == data["user_id"]
        assert payload["role"] == data["role"]

    def test_expired_token_raises_401(self):
        from fastapi import HTTPException

        data = {"sub": "x", "user_id": str(uuid.uuid4()),
                "tenant_id": str(uuid.uuid4()), "role": "viewer"}
        # Manually build an already-expired token
        from jose import jwt as _jwt
        payload = {**data, "exp": datetime.now(timezone.utc) - timedelta(seconds=1)}
        expired = _jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)

        with pytest.raises(HTTPException) as exc_info:
            decode_access_token(expired)
        assert exc_info.value.status_code == 401

    def test_tampered_token_raises_401(self):
        from fastapi import HTTPException
        token = create_access_token({"sub": "x", "user_id": "y",
                                     "tenant_id": "z", "role": "r"})
        with pytest.raises(HTTPException):
            decode_access_token(token + "tampered")


class TestRefreshToken:
    def test_generate_length(self):
        t = create_refresh_token()
        # secrets.token_hex(64) → 128 hex characters
        assert len(t) == 128
        assert all(c in "0123456789abcdef" for c in t)

    def test_store_and_consume(self):
        token = create_refresh_token()
        store_refresh_token(token, "uid", "tid", "superadmin")

        payload = consume_refresh_token(token)
        assert payload["user_id"] == "uid"
        assert payload["tenant_id"] == "tid"
        assert payload["role"] == "superadmin"

        # Token should be gone after consume (rotation)
        assert consume_refresh_token(token) is None

    def test_consume_nonexistent(self):
        assert consume_refresh_token("ghost") is None


# ===========================================================================
# HTTP endpoint tests — use the `client` fixture from conftest.py
# ===========================================================================

@pytest_asyncio.fixture
async def seeded(client: AsyncClient, db_session: AsyncSession):
    """
    Seed the demo tenant + users and return the response JSON.
    Subsequent tests in this module reuse the same DB transaction
    (rolled back after each test).
    """
    resp = await client.post("/api/v1/admin/seed")
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _login(client: AsyncClient, email: str, password: str,
                 tenant: str = "demo") -> dict:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
        headers={"X-Tenant-Slug": tenant},
    )
    return resp


# ---------------------------------------------------------------------------
# Seed
# ---------------------------------------------------------------------------

async def test_seed_creates_three_users(client: AsyncClient):
    resp = await client.post("/api/v1/admin/seed")
    assert resp.status_code == 201
    data = resp.json()
    assert "tenant_id" in data
    assert "superadmin" in data["user_ids"]
    assert "dept_admin" in data["user_ids"]
    assert "viewer" in data["user_ids"]


async def test_seed_duplicate_returns_409(client: AsyncClient):
    await client.post("/api/v1/admin/seed")
    resp = await client.post("/api/v1/admin/seed")
    assert resp.status_code == 409


# ---------------------------------------------------------------------------
# Login
# ---------------------------------------------------------------------------

async def test_login_success(client: AsyncClient, seeded):
    resp = await _login(client, "admin@demo.edu", "admin1234")
    assert resp.status_code == 200
    data = resp.json()
    assert data["token_type"] == "bearer"
    assert "access_token" in data
    assert "refresh_token" in data
    assert data["expires_in"] == settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60


async def test_login_wrong_password(client: AsyncClient, seeded):
    resp = await _login(client, "admin@demo.edu", "WRONG")
    assert resp.status_code == 401


async def test_login_wrong_tenant(client: AsyncClient, seeded):
    resp = await _login(client, "admin@demo.edu", "admin1234", tenant="nonexistent")
    assert resp.status_code == 404


async def test_login_wrong_email(client: AsyncClient, seeded):
    resp = await _login(client, "nobody@demo.edu", "admin1234")
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Stage 15: rate limiting (10/minute per client IP)
# ---------------------------------------------------------------------------

async def test_login_rate_limited_after_ten_calls_per_minute(client: AsyncClient, seeded):
    for i in range(10):
        resp = await _login(client, "admin@demo.edu", "WRONG")
        assert resp.status_code == 401, f"call {i + 1} unexpectedly returned {resp.status_code}"

    resp = await _login(client, "admin@demo.edu", "WRONG")
    assert resp.status_code == 429
    assert resp.json() == {"detail": "Rate limit exceeded. Please wait before retrying."}


# ---------------------------------------------------------------------------
# /auth/me
# ---------------------------------------------------------------------------

async def test_me_valid_token(client: AsyncClient, seeded):
    resp = await _login(client, "admin@demo.edu", "admin1234")
    token = resp.json()["access_token"]

    me_resp = await client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}
    )
    assert me_resp.status_code == 200
    data = me_resp.json()
    assert data["email"] == "admin@demo.edu"
    assert data["role"] == "superadmin"


async def test_me_invalid_token(client: AsyncClient):
    me_resp = await client.get(
        "/api/v1/auth/me", headers={"Authorization": "Bearer not.a.token"}
    )
    assert me_resp.status_code == 401


async def test_me_missing_auth(client: AsyncClient):
    resp = await client.get("/api/v1/auth/me")
    assert resp.status_code in (401, 403)  # HTTPBearer: 403 older FastAPI, 401 newer


# ---------------------------------------------------------------------------
# Refresh token rotation
# ---------------------------------------------------------------------------

async def test_refresh_returns_new_tokens(client: AsyncClient, seeded):
    login_resp = await _login(client, "admin@demo.edu", "admin1234")
    old_refresh = login_resp.json()["refresh_token"]

    refresh_resp = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": old_refresh}
    )
    assert refresh_resp.status_code == 200
    data = refresh_resp.json()
    assert "access_token" in data
    new_refresh = data["refresh_token"]
    assert new_refresh != old_refresh   # token was rotated


async def test_refresh_old_token_invalid_after_rotation(client: AsyncClient, seeded):
    login_resp = await _login(client, "admin@demo.edu", "admin1234")
    old_refresh = login_resp.json()["refresh_token"]

    # First refresh consumes the token
    await client.post("/api/v1/auth/refresh", json={"refresh_token": old_refresh})

    # Second use of the same token must fail
    resp2 = await client.post("/api/v1/auth/refresh", json={"refresh_token": old_refresh})
    assert resp2.status_code == 401


async def test_refresh_with_invalid_token(client: AsyncClient):
    resp = await client.post("/api/v1/auth/refresh", json={"refresh_token": "ghost"})
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Logout
# ---------------------------------------------------------------------------

async def test_logout_returns_204(client: AsyncClient, seeded):
    login_resp = await _login(client, "admin@demo.edu", "admin1234")
    tokens = login_resp.json()
    access_token = tokens["access_token"]
    refresh_token = tokens["refresh_token"]

    logout_resp = await client.post(
        "/api/v1/auth/logout",
        json={"refresh_token": refresh_token},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert logout_resp.status_code == 204


async def test_refresh_fails_after_logout(client: AsyncClient, seeded):
    """Full flow: login → logout → refresh must fail with 401."""
    login_resp = await _login(client, "admin@demo.edu", "admin1234")
    tokens = login_resp.json()
    access_token = tokens["access_token"]
    refresh_token = tokens["refresh_token"]

    await client.post(
        "/api/v1/auth/logout",
        json={"refresh_token": refresh_token},
        headers={"Authorization": f"Bearer {access_token}"},
    )

    refresh_resp = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": refresh_token}
    )
    assert refresh_resp.status_code == 401


# ---------------------------------------------------------------------------
# RBAC
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture
async def rbac_app(db_session: AsyncSession):
    """
    Minimal FastAPI app with one route protected by require_role(["superadmin"]).
    Uses the same dependency overrides as the main client fixture.
    """
    test_app = FastAPI()

    @test_app.get("/superadmin-only")
    async def _admin_route(user: User = Depends(require_role(["superadmin"]))):
        return {"ok": True, "role": user.role}

    async def _override_get_db():
        yield db_session

    test_app.dependency_overrides[get_db] = _override_get_db
    return test_app


async def test_rbac_superadmin_can_access(
    client: AsyncClient, seeded, rbac_app: FastAPI, db_session: AsyncSession
):
    token = (await _login(client, "admin@demo.edu", "admin1234")).json()["access_token"]
    async with AsyncClient(
        transport=ASGITransport(app=rbac_app), base_url="http://test"
    ) as ac:
        resp = await ac.get("/superadmin-only",
                            headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200


async def test_rbac_dept_admin_gets_403(
    client: AsyncClient, seeded, rbac_app: FastAPI, db_session: AsyncSession
):
    token = (await _login(client, "dept@demo.edu", "dept1234")).json()["access_token"]
    async with AsyncClient(
        transport=ASGITransport(app=rbac_app), base_url="http://test"
    ) as ac:
        resp = await ac.get("/superadmin-only",
                            headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403


async def test_rbac_viewer_gets_403(
    client: AsyncClient, seeded, rbac_app: FastAPI
):
    token = (await _login(client, "view@demo.edu", "view1234")).json()["access_token"]
    async with AsyncClient(
        transport=ASGITransport(app=rbac_app), base_url="http://test"
    ) as ac:
        resp = await ac.get("/superadmin-only",
                            headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# Multi-tenancy isolation
# ---------------------------------------------------------------------------

async def test_multitenant_user_cannot_access_other_tenant(
    db_session: AsyncSession
):
    """
    A JWT for a user in tenant A must not authenticate in tenant B context.

    We simulate this by:
    1. Creating two tenants and one user each in the test DB.
    2. Crafting a JWT for tenant-A's user.
    3. Overriding the DB dependency so get_current_user queries tenant B's
       scoped session (which returns None for tenant-A's user ID).
    4. Asserting that /auth/me returns 401.
    """
    tenant_a_id = uuid.uuid4()
    tenant_b_id = uuid.uuid4()
    user_a_id = uuid.uuid4()

    # Insert both tenants and user-A
    tenant_a = Tenant(id=tenant_a_id, name="Tenant A", slug="tenant-a")
    tenant_b = Tenant(id=tenant_b_id, name="Tenant B", slug="tenant-b")
    user_a = User(
        id=user_a_id,
        tenant_id=tenant_a_id,
        email="user@tenant-a.edu",
        hashed_password="$2b$12$stubhashnotusedinthistest......",  # not verified here
        role="viewer",
        is_active=True,
    )
    db_session.add(tenant_a)
    db_session.add(tenant_b)
    db_session.add(user_a)
    await db_session.flush()

    # JWT carries tenant-A's IDs
    token = create_access_token({
        "sub": user_a.email,
        "user_id": str(user_a_id),
        "tenant_id": str(tenant_a_id),
        "role": "viewer",
    })

    # Override get_db to return a session scoped to tenant-B
    # In production the do_orm_execute hook adds WHERE tenant_id = tenant_b_id;
    # here we simulate that result by having the session return None for the
    # user lookup (user_a does not belong to tenant_b).
    from unittest.mock import AsyncMock, MagicMock

    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = None  # cross-tenant: not found

    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(return_value=mock_result)

    async def _override_get_db_b():
        yield mock_session

    test_app = FastAPI()

    @test_app.get("/auth/me")
    async def _me(user: User = Depends(get_current_user)):
        return {"email": user.email}

    test_app.dependency_overrides[get_db] = _override_get_db_b

    async with AsyncClient(
        transport=ASGITransport(app=test_app), base_url="http://test"
    ) as ac:
        resp = await ac.get("/auth/me", headers={"Authorization": f"Bearer {token}"})

    assert resp.status_code == 401, (
        "Expected 401 when user_id from tenant-A is looked up in tenant-B scope; "
        f"got {resp.status_code}: {resp.text}"
    )
