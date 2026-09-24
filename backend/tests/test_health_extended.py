"""
Stage 15 — extended /health endpoint tests.

GET /health checks the database (``SELECT 1``) live, on every call, rather
than just reporting "ok" because the process is running. These tests cover
both the happy path and the degraded path (DB unreachable). Redis is no
longer part of this deployment (single-server, BackgroundTasks-based), so
it's no longer part of the health check.
"""
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_db
from app.main import app


@pytest.mark.asyncio
async def test_health_healthy_when_db_up(client: AsyncClient):
    """With the DB reachable, /health reports 'healthy' and the check 'ok'."""
    response = await client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "healthy"
    assert data["checks"]["postgres"] == "ok"


@pytest.mark.asyncio
async def test_health_degraded_when_db_down(client: AsyncClient, db_session: AsyncSession):
    """If the DB check raises, /health reports 'degraded' and the postgres
    check starts with 'error:'."""

    class _BrokenSession:
        """A stand-in for AsyncSession whose .execute() always raises,
        simulating an unreachable/broken database connection."""

        async def execute(self, *args, **kwargs):
            raise ConnectionError("could not connect to server")

    async def _override_get_db():
        yield _BrokenSession()

    app.dependency_overrides[get_db] = _override_get_db
    try:
        response = await client.get("/health")
    finally:
        # Restore the normal (working) DB override the `client` fixture set,
        # so this test doesn't leak into whichever test runs next.
        async def _restore_get_db():
            yield db_session

        app.dependency_overrides[get_db] = _restore_get_db

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "degraded"
    assert data["checks"]["postgres"].startswith("error:")
