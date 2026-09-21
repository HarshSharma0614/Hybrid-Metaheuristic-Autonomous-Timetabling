"""
FastAPI injectable dependencies shared across all route modules.
"""
import uuid

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import decode_access_token
from app.db.models import User
from app.db.session import current_tenant_id, get_db

# ---------------------------------------------------------------------------
# Re-export get_db for convenience (routes import from deps)
# ---------------------------------------------------------------------------

get_db = get_db  # noqa: F811 — intentional re-export

# ---------------------------------------------------------------------------
# JWT authentication
# ---------------------------------------------------------------------------

_bearer = HTTPBearer()


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(_bearer),
    db: AsyncSession = Depends(get_db),
) -> User:
    """
    Decode the bearer JWT, resolve the user from the DB, and set the
    per-request tenant context so all subsequent ORM queries are
    automatically filtered to the correct tenant.
    """
    payload = decode_access_token(credentials.credentials)

    user_id_str: str | None = payload.get("user_id")
    tenant_id_str: str | None = payload.get("tenant_id")

    if not user_id_str or not tenant_id_str:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Malformed token payload",
        )

    try:
        user_uuid = uuid.UUID(user_id_str)
        tenant_uuid = uuid.UUID(tenant_id_str)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid UUID in token",
        )

    # Pin the tenant context — the do_orm_execute event will inject
    # WHERE tenant_id = <tenant_uuid> on every subsequent ORM SELECT.
    current_tenant_id.set(tenant_uuid)

    result = await db.execute(
        select(User).where(User.id == user_uuid)
    )
    user = result.scalar_one_or_none()

    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or account disabled",
        )

    return user


# ---------------------------------------------------------------------------
# Role-based access control
# ---------------------------------------------------------------------------

def require_role(allowed_roles: list[str]):
    """
    Factory that returns a FastAPI dependency enforcing role membership.

    Usage:
        @router.get("/admin-only")
        async def admin_route(user = Depends(require_role(["superadmin"]))):
            ...
    """
    async def _check(user: User = Depends(get_current_user)) -> User:
        if user.role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Role '{user.role}' is not permitted. Required: {allowed_roles}",
            )
        return user

    return _check
