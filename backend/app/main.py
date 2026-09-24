from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from prometheus_fastapi_instrumentator import Instrumentator
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1 import router as v1_router
from app.core.config import settings
from app.core.deps import get_db
from app.core.logging import configure_logging, log
from app.core.rate_limit import limiter

# app.core.logging already configured a sensible JSON-logging default at
# import time, so nothing is ever left unconfigured; this just re-applies
# the level from settings.LOG_LEVEL once settings exist.
configure_logging(settings.LOG_LEVEL)

app = FastAPI(
    title="Enterprise Timetabling Solver API",
    version=settings.APP_VERSION,
)

# ---------------------------------------------------------------------------
# Rate limiting (slowapi) — per-route limits are declared with
# @limiter.limit(...) on the individual endpoints in app.api.v1.jobs
# (POST /jobs/solve) and app.api.v1.auth (POST /auth/login); this just
# wires the shared Limiter instance into the app.
# ---------------------------------------------------------------------------

app.state.limiter = limiter


@app.exception_handler(RateLimitExceeded)
async def rate_limit_exceeded_handler(request: Request, exc: RateLimitExceeded) -> JSONResponse:
    return JSONResponse(
        status_code=429,
        content={"detail": "Rate limit exceeded. Please wait before retrying."},
    )


app.add_middleware(SlowAPIMiddleware)

# ---------------------------------------------------------------------------
# CORS
# ---------------------------------------------------------------------------

app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.CORS_ORIGINS.split(",")],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(v1_router, prefix="/api/v1")

# ---------------------------------------------------------------------------
# Prometheus metrics — GET /metrics (Nginx restricts this to localhost;
# see nginx/nginx.conf). Auto-instruments every route with
# http_requests_total and http_request_duration_seconds.
# ---------------------------------------------------------------------------

Instrumentator().instrument(app).expose(app, endpoint="/metrics")


# ---------------------------------------------------------------------------
# Health check — verifies the API process itself and its DB dependency are
# reachable, so an orchestrator (Docker Compose healthcheck, Kubernetes
# liveness/readiness probe, an uptime monitor behind Nginx) can tell
# "process is up" apart from "process is up but can't do anything useful".
# Redis is no longer a dependency of this deployment (single-server,
# BackgroundTasks-based), so it's no longer checked here.
# ---------------------------------------------------------------------------


@app.get("/health")
async def health(db: AsyncSession = Depends(get_db)) -> dict:
    checks: dict[str, str] = {}

    try:
        await db.execute(text("SELECT 1"))
        checks["postgres"] = "ok"
    except Exception as exc:  # noqa: BLE001 — health check must never raise
        checks["postgres"] = f"error:{exc}"

    overall = "healthy" if all(v == "ok" for v in checks.values()) else "degraded"
    if overall == "degraded":
        log.warning("api.health.degraded", checks=checks)

    return {"status": overall, "checks": checks, "version": settings.APP_VERSION}


@app.get("/api/v1/health")
async def health_v1() -> dict:
    """
    Lightweight liveness check at the same /api/v1 prefix the UI calls
    everything else under (distinct from GET /health above, which also
    checks the DB dependency). Used by the frontend and by deployment
    smoke tests that only want to know the process is up.
    """
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Static frontend (plain HTML/CSS/JS, mounted at /ui) — replaces the old
# React/TypeScript SPA and the Streamlit analytics sidecar. Mounted AFTER
# every /api/v1 route is registered above, so StaticFiles' prefix match on
# /ui never shadows the API. The root path redirects into the UI.
# ---------------------------------------------------------------------------

from fastapi.staticfiles import StaticFiles  # noqa: E402
from pathlib import Path  # noqa: E402

_FRONTEND_DIR = Path(__file__).parent.parent.parent / "frontend"
if _FRONTEND_DIR.exists():
    app.mount("/ui", StaticFiles(directory=str(_FRONTEND_DIR), html=True), name="ui")

from fastapi.responses import RedirectResponse  # noqa: E402


@app.get("/", include_in_schema=False)
async def root():
    return RedirectResponse(url="/ui/login.html", status_code=302)
