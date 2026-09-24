"""
Shared pytest fixtures.

Database strategy
-----------------
We run tests against an in-memory SQLite database (aiosqlite) -- the same
engine/driver family production now uses -- and create every model table
once per session (see _ALL_TABLES). ARRAY columns are swapped for a JSON
variant in models.py, so they create cleanly under SQLite.
"""
from typing import AsyncGenerator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.db.models import (
    AuditLog,
    Course,
    Enrollment,
    Instructor,
    Room,
    Schedule,
    ScheduleJob,
    ScheduleVersion,
    Section,
    Tenant,
    TimeSlot,
    User,
)
from app.core.rate_limit import limiter
from app.db.session import get_db
from app.main import app

# ---------------------------------------------------------------------------
# In-memory SQLite engine (shared within a test session)
# ---------------------------------------------------------------------------

TEST_DB_URL = "sqlite+aiosqlite:///:memory:"

_test_engine = create_async_engine(TEST_DB_URL, connect_args={"check_same_thread": False})
_TestSession = async_sessionmaker(_test_engine, class_=AsyncSession, expire_on_commit=False)

# All 12 models. Order matters for FK creation: Schedule must precede
# ScheduleVersion (FK -> schedules) and ScheduleJob (FKs -> schedule_versions);
# AuditLog goes last (FKs -> tenants, users). Drop runs in reverse.
# SQLAlchemy's ARRAY columns are swapped for a sqlite-compatible JSON variant
# in models.py so these create cleanly under sqlite.
_ALL_TABLES = [
    Tenant, User, Course, Room, Instructor, TimeSlot, Section,
    Enrollment, Schedule, ScheduleVersion, ScheduleJob, AuditLog,
]


@pytest_asyncio.fixture(scope="session", autouse=True)
async def _create_tables():
    """Create every model table used by the test suite, once per session."""
    async with _test_engine.begin() as conn:
        for table in _ALL_TABLES:
            await conn.run_sync(table.__table__.create, checkfirst=True)
    yield
    async with _test_engine.begin() as conn:
        for table in reversed(_ALL_TABLES):
            await conn.run_sync(table.__table__.drop, checkfirst=True)


# ---------------------------------------------------------------------------
# Per-test DB session (rolls back between tests)
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture
async def db_session() -> AsyncGenerator[AsyncSession, None]:
    """
    Yield a fresh AsyncSession for each test, wrapped in a SAVEPOINT
    that is rolled back at the end so tests don't pollute each other.
    """
    async with _test_engine.connect() as conn:
        await conn.begin()
        session = AsyncSession(bind=conn, expire_on_commit=False)
        try:
            yield session
        finally:
            await session.close()
            await conn.rollback()


# ---------------------------------------------------------------------------
# Rate limiter (stage 15)
# ---------------------------------------------------------------------------
#
# slowapi's Limiter keeps its counters in a process-level (module-level, by
# default in-memory) store, not per-test-client. Without resetting it, a
# test file that happens to call POST /auth/login or POST /jobs/solve more
# than a handful of times across the whole suite would start tripping 429s
# in *unrelated* tests purely because of call order/accumulation. Reset it
# before every test so each test's rate-limit budget starts fresh — the
# one test that specifically exercises the 429 path (test_rate_limiting.py)
# still sees the limit kick in within that single test, since it makes all
# of its own calls after this reset.
@pytest.fixture(autouse=True)
def _reset_rate_limiter():
    limiter.reset()
    yield


# ---------------------------------------------------------------------------
# FastAPI test client with overridden dependencies
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture
async def client(db_session: AsyncSession) -> AsyncGenerator[AsyncClient, None]:
    """
    httpx.AsyncClient wired to the FastAPI app with:
      - get_db  → the test SQLite session
    """
    async def _override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_get_db

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as ac:
            yield ac
    finally:
        app.dependency_overrides.clear()
