"""
Async database session and multi-tenancy enforcement.
Now uses SQLite via aiosqlite. WAL mode is enabled so BackgroundTasks
(which write via a separate sync engine) can run concurrently with API reads.
"""
import uuid
from contextvars import ContextVar
from typing import AsyncGenerator, Optional

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from app.core.config import settings

# ── Engine ────────────────────────────────────────────────────────────────────

_connect_args = {}
if "sqlite" in settings.DATABASE_URL:
    _connect_args = {"check_same_thread": False}

async_engine = create_async_engine(
    settings.DATABASE_URL,
    echo=False,
    connect_args=_connect_args,
)

# Enable WAL mode and foreign-key enforcement for SQLite.
# WAL lets the Background solve task write while API handlers read concurrently.
if "sqlite" in settings.DATABASE_URL:
    @event.listens_for(async_engine.sync_engine, "connect")
    def _set_sqlite_pragmas(dbapi_conn, _record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

AsyncSessionLocal = async_sessionmaker(
    async_engine,
    expire_on_commit=False,
    class_=AsyncSession,
)

# ── Tenant context ────────────────────────────────────────────────────────────

current_tenant_id: ContextVar[Optional[uuid.UUID]] = ContextVar(
    "current_tenant_id", default=None
)

# ── Row-level tenant isolation ────────────────────────────────────────────────

@event.listens_for(Session, "do_orm_execute")
def _enforce_tenant_isolation(execute_state) -> None:
    if execute_state.is_column_load or execute_state.is_relationship_load:
        return
    tid = current_tenant_id.get()
    if tid is None or not execute_state.is_select:
        return
    if not execute_state.all_mappers:
        return
    for mapper in execute_state.all_mappers:
        entity_cls = mapper.class_
        if hasattr(entity_cls, "tenant_id"):
            execute_state.statement = execute_state.statement.where(
                entity_cls.tenant_id == tid
            )

# ── FastAPI dependency ─────────────────────────────────────────────────────────

async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
