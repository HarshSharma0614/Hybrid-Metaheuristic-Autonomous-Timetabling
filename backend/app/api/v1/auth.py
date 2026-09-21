"""
Authentication routes: login, token refresh, logout, current-user.
"""
from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_user, get_db
from app.core.logging import log
from app.core.rate_limit import limiter
from app.core.security import (
    consume_refresh_token,
    create_access_token,
    create_refresh_token,
    delete_refresh_token,
    store_refresh_token,
    verify_password,
)
from app.db.models import Tenant, User
from app.schemas.auth import LoginRequest, TokenResponse, UserRead
from app.core.config import settings

router = APIRouter(prefix="/auth", tags=["auth"])


# ---------------------------------------------------------------------------
# POST /auth/login
# ---------------------------------------------------------------------------

@router.post("/login", response_model=TokenResponse)
@limiter.limit("10/minute")
async def login(
    request: Request,
    body: LoginRequest,
    x_tenant_slug: str = Header(..., alias="X-Tenant-Slug"),
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    """
    Exchange email + password for an access token and a refresh token.
    The X-Tenant-Slug header scopes the lookup to a specific tenant.
    """
    # 1. Resolve tenant by slug
    result = await db.execute(select(Tenant).where(Tenant.slug == x_tenant_slug))
    tenant = result.scalar_one_or_none()
    if tenant is None:
        log.warning("auth.login.failed", email=body.email, tenant_slug=x_tenant_slug)
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"Tenant '{x_tenant_slug}' not found")

    # 2. Look up user within that tenant
    result = await db.execute(
        select(User).where(
            User.email == body.email,
            User.tenant_id == tenant.id,
        )
    )
    user = result.scalar_one_or_none()

    if user is None or not verify_password(body.password, user.hashed_password):
        log.warning("auth.login.failed", email=body.email, tenant_slug=x_tenant_slug)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Invalid credentials")

    if not user.is_active:
        log.warning("auth.login.failed", email=body.email, tenant_slug=x_tenant_slug)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Account disabled")

    # 3. Issue tokens
    access_token = create_access_token({
        "sub": user.email,
        "user_id": str(user.id),
        "tenant_id": str(user.tenant_id),
        "role": user.role,
    })
    refresh_token = create_refresh_token()
    store_refresh_token(refresh_token, str(user.id),
                        str(user.tenant_id), user.role)

    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        token_type="bearer",
        expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )


# ---------------------------------------------------------------------------
# POST /auth/refresh
# ---------------------------------------------------------------------------

class RefreshRequest(BaseModel):
    refresh_token: str


@router.post("/refresh", response_model=TokenResponse)
async def refresh(
    body: RefreshRequest,
) -> TokenResponse:
    """
    Exchange a valid refresh token for a new access token + rotated refresh token.
    The old refresh token is consumed (deleted) atomically.
    """
    payload = consume_refresh_token(body.refresh_token)
    if payload is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Refresh token invalid or expired")

    user_id = payload["user_id"]
    tenant_id = payload["tenant_id"]
    role = payload["role"]

    # Lookup user email for the 'sub' claim
    # We don't have access to the DB here without adding a dep; embed
    # enough info in the new token from the stored payload.
    access_token = create_access_token({
        "sub": user_id,      # use user_id as sub when email not cached
        "user_id": user_id,
        "tenant_id": tenant_id,
        "role": role,
    })

    # Rotate: issue a new refresh token
    new_refresh_token = create_refresh_token()
    store_refresh_token(new_refresh_token, user_id, tenant_id, role)

    return TokenResponse(
        access_token=access_token,
        refresh_token=new_refresh_token,
        token_type="bearer",
        expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )


# ---------------------------------------------------------------------------
# POST /auth/logout
# ---------------------------------------------------------------------------

class LogoutRequest(BaseModel):
    refresh_token: str


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    body: LogoutRequest,
    _user: User = Depends(get_current_user),
) -> None:
    """
    Invalidate the supplied refresh token.  Access token expires naturally.
    """
    delete_refresh_token(body.refresh_token)


# ---------------------------------------------------------------------------
# GET /auth/me
# ---------------------------------------------------------------------------

@router.get("/me", response_model=UserRead)
async def me(current_user: User = Depends(get_current_user)) -> UserRead:
    """Return the authenticated user's profile."""
    return current_user
