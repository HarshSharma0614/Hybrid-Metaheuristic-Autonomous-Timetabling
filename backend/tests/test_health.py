"""
Basic /health smoke test — see test_health_extended.py (stage 15) for the
DB-down degraded-status coverage.
"""
import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_health(client: AsyncClient):
    response = await client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "healthy"
    assert data["checks"] == {"postgres": "ok"}
