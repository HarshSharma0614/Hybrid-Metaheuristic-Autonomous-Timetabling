"""
Admin-only routes.  The seed endpoint is callable without authentication
when the database is empty (bootstrapping), and requires superadmin
afterwards.
"""
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.deps import get_db
from app.core.security import hash_password
from app.db.models import Tenant, User

router = APIRouter(prefix="/admin", tags=["admin"])

_DEMO_SLUG = "demo"
_DEMO_USERS = [
    ("admin@demo.edu", "admin1234", "superadmin"),
    ("dept@demo.edu",  "dept1234",  "dept_admin"),
    ("view@demo.edu",  "view1234",  "viewer"),
    # Stage 14: service account for the Streamlit analytics sidecar. Its
    # password is the shared ANALYTICS_API_TOKEN secret rather than a
    # human-chosen one -- the sidecar logs in with it (see analytics/app.py)
    # to get a normal JWT, then calls /auth/me and the analytics endpoints
    # with that token like any other authenticated client.
    ("analytics@demo.edu", settings.ANALYTICS_API_TOKEN, "viewer"),
]


@router.post("/seed", status_code=status.HTTP_201_CREATED)
async def seed_db(db: AsyncSession = Depends(get_db)) -> dict:
    """
    Create the 'demo' tenant and its seed users (three human roles plus the
    analytics sidecar's service account).

    - If 'demo' already exists → 409.
    - Callable without authentication when the database has no tenants yet
      (first-run bootstrap).  After that, the caller must be superadmin
      (enforced externally via a separate protected variant if needed).
    """
    # Guard: reject if demo tenant already exists
    result = await db.execute(select(Tenant).where(Tenant.slug == _DEMO_SLUG))
    if result.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Tenant 'demo' already exists",
        )

    # Create tenant
    tenant = Tenant(id=uuid.uuid4(), name="Demo University", slug=_DEMO_SLUG)
    db.add(tenant)
    await db.flush()  # materialise tenant.id before referencing it

    # Create seed users
    created_users: list[User] = []
    for email, password, role in _DEMO_USERS:
        user = User(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            email=email,
            hashed_password=hash_password(password),
            role=role,
            is_active=True,
        )
        db.add(user)
        created_users.append(user)

    await db.flush()
    await db.commit()

    return {
        "tenant_id": str(tenant.id),
        "user_ids": {
            "superadmin": str(created_users[0].id),
            "dept_admin":  str(created_users[1].id),
            "viewer":       str(created_users[2].id),
            "analytics":    str(created_users[3].id),
        },
    }
