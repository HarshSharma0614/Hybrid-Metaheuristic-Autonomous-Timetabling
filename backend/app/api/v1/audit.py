"""
Audit trail query API.

READ-ONLY by design: AuditLog is an append-only table (see the comment on
the model itself). This module exposes exactly one route -- GET /audit --
and deliberately has no POST, PUT, or DELETE. Rows are written only via
app.core.audit_writer.write_audit() (from the async API layer) or directly
by the Celery solve pipeline (app/tasks/solver_tasks.py, which uses its own
sync Session) -- never from here.
"""
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_db, require_role
from app.db.models import AuditLog, User
from app.schemas.audit import AuditLogRead

router = APIRouter(prefix="/audit", tags=["audit"])

_READ_ROLES = ["viewer", "dept_admin", "superadmin"]


@router.get("", response_model=list[AuditLogRead])
async def list_audit_log(
    entity_type: Optional[str] = None,
    entity_id: Optional[str] = None,
    from_dt: Optional[datetime] = None,
    to_dt: Optional[datetime] = None,
    skip: int = 0,
    limit: int = 50,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role(_READ_ROLES)),
) -> list[AuditLog]:
    """
    Query the audit trail for the current tenant (auto-filtered by the
    tenant-isolation event), most recent first. Any authenticated role,
    including viewer, can read it -- audit visibility is not a write
    privilege.
    """
    stmt = select(AuditLog)
    if entity_type is not None:
        stmt = stmt.where(AuditLog.entity_type == entity_type)
    if entity_id is not None:
        stmt = stmt.where(AuditLog.entity_id == entity_id)
    if from_dt is not None:
        stmt = stmt.where(AuditLog.created_at >= from_dt)
    if to_dt is not None:
        stmt = stmt.where(AuditLog.created_at <= to_dt)

    stmt = stmt.order_by(AuditLog.created_at.desc()).offset(skip).limit(limit)

    result = await db.execute(stmt)
    return result.scalars().all()
