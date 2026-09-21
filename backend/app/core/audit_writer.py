"""
Shared helper for writing AuditLog rows from the async API layer.

AuditLog is append-only (see the comment on the model itself) -- every
route that mutates tenant data should call write_audit() instead of
constructing an AuditLog row and db.add()'ing it inline, so the shape of
an audit entry stays identical everywhere it's written from.

Note: the Celery solve pipeline (app/tasks/solver_tasks.py) writes its own
AuditLog rows directly because it runs on a synchronous SQLAlchemy Session,
not the AsyncSession this helper takes -- this utility is for the FastAPI
route layer only.
"""
import uuid
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditLog


async def write_audit(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: Optional[uuid.UUID],
    action: str,
    entity_type: str,
    entity_id: str,
    old_value: Optional[Any] = None,
    new_value: Optional[Any] = None,
    ip_address: Optional[str] = None,
    commit: bool = True,
) -> AuditLog:
    """
    Create and commit a single AuditLog row.

    Commits immediately (rather than just flushing) so the audit trail is
    durable even if the caller's own commit happens later or is itself
    the very next line -- an audit entry should never be lost to a
    subsequent rollback on unrelated work in the same request.

    Pass ``commit=False`` when the audited change and its audit row must
    succeed or fail TOGETHER (e.g. the override endpoint: a new
    ScheduleVersion and the entry that explains it). The row is then only
    flushed; the caller owns the commit.
    """
    entry = AuditLog(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        user_id=user_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        old_value=old_value,
        new_value=new_value,
        ip_address=ip_address,
    )
    db.add(entry)
    if not commit:
        await db.flush()
        return entry
    await db.commit()
    await db.refresh(entry)
    return entry
