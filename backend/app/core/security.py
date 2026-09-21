"""
Core security utilities: password hashing, JWT access tokens, and
opaque refresh tokens stored in an in-process dict.
"""
import secrets
import time
from datetime import datetime, timedelta, timezone

import bcrypt as _bcrypt
from fastapi import HTTPException, status
from jose import JWTError, jwt

from app.core.config import settings

# ---------------------------------------------------------------------------
# Password hashing  (bcrypt, cost-factor 12)
# Use the bcrypt package directly — passlib 1.7.x is incompatible with
# bcrypt ≥ 4.0 (dropped __about__), so we call the C extension ourselves.
# ---------------------------------------------------------------------------

_BCRYPT_ROUNDS = 12


def hash_password(plain: str) -> str:
    return _bcrypt.hashpw(plain.encode(), _bcrypt.gensalt(rounds=_BCRYPT_ROUNDS)).decode()


def verify_password(plain: str, hashed: str) -> bool:
    return _bcrypt.checkpw(plain.encode(), hashed.encode())


# ---------------------------------------------------------------------------
# JWT access tokens
# ---------------------------------------------------------------------------

def create_access_token(data: dict) -> str:
    """
    Create a signed HS256 JWT.  Adds `exp` based on ACCESS_TOKEN_EXPIRE_MINUTES.
    `data` should contain: sub, user_id, tenant_id, role.
    """
    payload = data.copy()
    expire = datetime.now(timezone.utc) + timedelta(
        minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES
    )
    payload["exp"] = expire
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def decode_access_token(token: str) -> dict:
    """
    Decode and verify a JWT.  Raises HTTP 401 on any failure.
    Returns the full payload dict.
    """
    try:
        payload = jwt.decode(
            token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM]
        )
        return payload
    except JWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token invalid or expired",
            headers={"WWW-Authenticate": "Bearer"},
        )


# ---------------------------------------------------------------------------
# Opaque refresh tokens  (stored in an in-process dict, NOT JWTs)
# ---------------------------------------------------------------------------

def create_refresh_token() -> str:
    """Generate a cryptographically random 128-hex-char (64-byte) opaque token."""
    return secrets.token_hex(64)


# In-memory refresh token store. Tokens are lost if the process restarts.
# Users will need to log in again after a server restart. This is acceptable
# for a single-server venv deployment. For multi-process or production use,
# replace this dict with a database-backed RefreshToken table.
_REFRESH_STORE: dict[str, dict] = {}


def _purge_expired_tokens() -> None:
    """Remove expired entries from _REFRESH_STORE in-place."""
    now = time.time()
    expired = [k for k, v in _REFRESH_STORE.items() if v["expires"] < now]
    for k in expired:
        del _REFRESH_STORE[k]


# Simple counter so purge runs at most once every 50 logins,
# not on every single login.
_store_call_count = 0


def store_refresh_token(token: str, user_id: str, tenant_id: str, role: str) -> None:
    """
    Persist a refresh token in the in-process store.
    TTL: REFRESH_TOKEN_EXPIRE_DAYS days (checked lazily, on consume).
    """
    global _store_call_count
    _store_call_count += 1
    if _store_call_count % 50 == 0:
        _purge_expired_tokens()
    ttl_seconds = int(settings.REFRESH_TOKEN_EXPIRE_DAYS * 24 * 3600)
    _REFRESH_STORE[token] = {
        "user_id": user_id,
        "tenant_id": tenant_id,
        "role": role,
        "expires": time.time() + ttl_seconds,
    }


def consume_refresh_token(token: str) -> dict | None:
    """
    Atomically fetch and delete a refresh token from the in-process store.
    Returns the stored payload dict, or None if the token doesn't exist or
    has expired.
    """
    data = _REFRESH_STORE.pop(token, None)
    if data is None:
        return None
    if time.time() > data["expires"]:
        return None
    return data


def delete_refresh_token(token: str) -> None:
    """Remove a refresh token from the in-process store (used during logout)."""
    _REFRESH_STORE.pop(token, None)
