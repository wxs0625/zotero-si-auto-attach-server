from __future__ import annotations

import secrets
from typing import Optional

from fastapi import Cookie, Depends, Header, HTTPException, Request, status

from app.config import Settings
from app.key_store import AdminAuthStore, ApiKeyStore

ADMIN_SESSION_COOKIE = "sia_admin_session"


def extract_token(
    authorization: Optional[str] = None,
    x_api_key: Optional[str] = None,
) -> str:
    if x_api_key:
        val = x_api_key.strip()
        if val.lower().startswith("bearer "):
            val = val[7:].strip()
        if val:
            return val
    if authorization:
        val = authorization.strip()
        if val.lower().startswith("bearer "):
            return val[7:].strip()
        return val
    return ""


def verify_token_value(expected: str, provided: str) -> bool:
    if not expected:
        return True
    if not provided:
        return False
    return secrets.compare_digest(expected.encode("utf-8"), provided.encode("utf-8"))


def is_api_auth_required(settings: Settings, key_store: Optional[ApiKeyStore]) -> bool:
    if (settings.api_key or "").strip():
        return True
    if key_store is not None and key_store.has_any_keys():
        return True
    return False


def check_client_token(
    provided: str,
    settings: Settings,
    key_store: Optional[ApiKeyStore],
) -> tuple[bool, bool]:
    """Return (is_valid, is_enabled)."""
    master = (settings.api_key or "").strip()
    if master and provided and secrets.compare_digest(master.encode("utf-8"), provided.encode("utf-8")):
        return True, True
    if key_store is not None and provided:
        entry = key_store.find_by_token(provided)
        if entry is not None:
            return True, entry.enabled
    return False, False


async def require_api_key(
    request: Request,
    authorization: Optional[str] = Header(default=None),
    x_api_key: Optional[str] = Header(default=None),
) -> Optional[str]:
    settings: Settings = request.app.state.settings
    key_store: Optional[ApiKeyStore] = getattr(request.app.state, "key_store", None)

    if not is_api_auth_required(settings, key_store):
        return None

    provided = extract_token(authorization=authorization, x_api_key=x_api_key)
    valid, enabled = check_client_token(provided, settings, key_store)
    if not valid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing API key",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="API key is disabled",
        )
    return provided


async def require_admin_auth(
    request: Request,
    authorization: Optional[str] = Header(default=None),
    x_admin_token: Optional[str] = Header(default=None),
    sia_admin_session: Optional[str] = Cookie(default=None),
) -> str:
    settings: Settings = request.app.state.settings
    admin_store: AdminAuthStore = request.app.state.admin_store

    if not admin_store.is_configured(settings):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Admin account not initialized",
        )

    token = (x_admin_token or "").strip() or extract_token(authorization=authorization) or (sia_admin_session or "").strip()
    if token:
        username = admin_store.verify_session_token(token, settings)
        if username:
            return username
        env_pw = (settings.admin_password or "").strip()
        if env_pw and secrets.compare_digest(token.encode("utf-8"), env_pw.encode("utf-8")):
            return admin_store.get_username(settings)

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Admin login required",
    )
