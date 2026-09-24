"""
GET /validate — run the preflight validator against the current
tenant's data already in the DB. Lets a caller check readiness before
triggering a CP-SAT solve, without having to re-upload anything.
"""
from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1._common import load_current_tenant_instance
from app.core.deps import get_db, require_role
from app.solver.preflight import ValidationResult, validate_instance

router = APIRouter(tags=["validate"])

_READ_ROLES = ["viewer", "dept_admin", "superadmin"]


@router.get("/validate", response_model=ValidationResult)
async def validate_readiness(
    db: AsyncSession = Depends(get_db),
    _user=Depends(require_role(_READ_ROLES)),
) -> ValidationResult:
    instance = await load_current_tenant_instance(db)
    return validate_instance(instance)
