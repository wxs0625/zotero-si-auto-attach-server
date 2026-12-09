from __future__ import annotations

from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from app import __version__
from app.auth import ADMIN_SESSION_COOKIE, extract_token, is_api_auth_required, require_admin_auth
from app.cache import FileCache
from app.config import (
    EDITABLE_FIELDS,
    Settings,
    load_runtime_overrides,
    save_runtime_overrides,
)
from app.http_client import HttpClient
from app.key_store import AdminAuthStore, ApiKeyStore
from app.zotero_auth import verify_zotero_account

ADMIN_HTML_PATH = Path(__file__).resolve().parent / "web" / "admin.html"
USER_HTML_PATH = Path(__file__).resolve().parent / "web" / "user.html"

router = APIRouter(tags=["admin"])


class AdminSetupRequest(BaseModel):
    username: str = Field(..., min_length=2, max_length=64)
    password: str = Field(..., min_length=4, max_length=128)


class AdminLoginRequest(BaseModel):
    username: str
    password: str


class AdminAccountUpdateRequest(BaseModel):
    currentPassword: str
    newUsername: str = Field(..., min_length=2, max_length=64)
    newPassword: str = Field(..., min_length=4, max_length=128)


class BatchKeysCreateRequest(BaseModel):
    count: int = Field(default=5, ge=1, le=100)
    dailyLimit: int = Field(default=10, ge=0, le=100000)
    prefix: str = Field(default="user", max_length=32)


class KeyUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, max_length=64)
    dailyLimit: Optional[int] = Field(default=None, ge=0, le=100000)
    enabled: Optional[bool] = None


class ZoteroRegisterRequest(BaseModel):
    zoteroKey: Optional[str] = Field(default="", max_length=128)
    zoteroUserId: Optional[str] = Field(default="", max_length=64)


class AdminConfigUpdate(BaseModel):
    response_mode: Optional[Literal["url", "base64"]] = None
    unpaywall_email: Optional[str] = None
    elsevier_api_key: Optional[str] = None
    use_curl_cffi: Optional[bool] = None
    allow_word_si: Optional[bool] = None
    exclude_non_si: Optional[bool] = None
    max_si_files: Optional[int] = Field(default=None, ge=1, le=20)
    cache_dir: Optional[str] = None
    cache_ttl_hours: Optional[int] = Field(default=None, ge=0, le=87600)
    allow_registration: Optional[bool] = None
    default_daily_limit: Optional[int] = Field(default=None, ge=0, le=100000)


def _is_container_path_mounted(resolved_str: str) -> bool:
    try:
        for line in Path("/proc/mounts").read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) >= 2:
                mp = parts[1].replace("\\040", " ")
                if mp != "/" and (resolved_str == mp or resolved_str.startswith(mp.rstrip("/") + "/")):
                    return True
    except OSError:
        return resolved_str.startswith("/app/data") or resolved_str.startswith("/app/cache")
    return False


def _set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=ADMIN_SESSION_COOKIE,
        value=token,
        httponly=True,
        samesite="lax",
        max_age=86400 * 7,
        path="/",
    )


@router.get("/", response_class=HTMLResponse, include_in_schema=False)
@router.get("/register", response_class=HTMLResponse, include_in_schema=False)
async def user_portal_page() -> HTMLResponse:
    html = USER_HTML_PATH.read_text(encoding="utf-8")
    return HTMLResponse(content=html)


@router.get("/admin", response_class=HTMLResponse, include_in_schema=False)
async def admin_page() -> HTMLResponse:
    html = ADMIN_HTML_PATH.read_text(encoding="utf-8")
    return HTMLResponse(content=html)


@router.get("/api/v1/public/status")
async def public_status(request: Request) -> dict:
    settings: Settings = request.app.state.settings
    key_store: ApiKeyStore = request.app.state.key_store
    summary = key_store.get_summary()
    return {
        "ok": True,
        "version": __version__,
        "allowRegistration": settings.allow_registration,
        "defaultDailyLimit": settings.default_daily_limit,
        "totalUsers": summary.get("zoteroUsers", 0),
        "timezone": settings.timezone,
    }


@router.post("/api/v1/auth/register-zotero")
async def register_zotero_account(payload: ZoteroRegisterRequest, request: Request) -> dict:
    settings: Settings = request.app.state.settings
    key_store: ApiKeyStore = request.app.state.key_store
    http_client: HttpClient = request.app.state.http_client

    key_input = (payload.zoteroKey or "").strip()
    id_input = (payload.zoteroUserId or "").strip()

    if not key_input and not id_input:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="请输入有效的 Zotero API Key 或 Zotero User ID",
        )

    verify_res = await verify_zotero_account(
        key=key_input or None,
        user_id=id_input or None,
        http_client=http_client,
    )
    if not verify_res.get("ok"):
        raise HTTPException(
            status_code=verify_res.get("status", 400),
            detail=verify_res.get("error", "Zotero 账号核验失败"),
        )

    user_id = str(verify_res["userId"])
    username = str(verify_res.get("username") or f"user_{user_id}")

    existing = key_store.find_by_zotero_user_id(user_id)
    if existing:
        entry = existing
        is_new = False
    else:
        if not settings.allow_registration:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="当前管理员已关闭新用户注册，请联系管理员",
            )
        entry, is_new = key_store.register_or_get_zotero_user(
            user_id=user_id,
            username=username,
            default_daily_limit=settings.default_daily_limit,
        )

    remaining = max(0, entry.daily_limit - entry.usage_count) if entry.daily_limit > 0 else 999999
    msg = (
        f"注册成功！已为 Zotero 账户 {username} 分配专属 API Key"
        if is_new
        else f"欢迎回来！已找到 Zotero 账户 {username} 的专属 API Key"
    )

    return {
        "ok": True,
        "isNew": is_new,
        "zoteroUsername": username,
        "zoteroUserId": user_id,
        "apiKey": entry.key,
        "dailyLimit": entry.daily_limit,
        "usageCount": entry.usage_count,
        "remaining": remaining,
        "enabled": entry.enabled,
        "message": msg,
    }


@router.get("/api/v1/admin/status")
async def admin_status(
    request: Request,
    authorization: Optional[str] = Header(default=None),
    x_admin_token: Optional[str] = Header(default=None),
    sia_admin_session: Optional[str] = Cookie(default=None),
) -> dict:
    settings: Settings = request.app.state.settings
    admin_store: AdminAuthStore = request.app.state.admin_store
    key_store: ApiKeyStore = request.app.state.key_store
    cache: FileCache = request.app.state.cache

    configured = admin_store.is_configured(settings)
    logged_in_user: Optional[str] = None
    if configured:
        token = (x_admin_token or "").strip() or extract_token(authorization=authorization) or (sia_admin_session or "").strip()
        if token:
            logged_in_user = admin_store.verify_session_token(token, settings)

    return {
        "ok": True,
        "version": __version__,
        "adminConfigured": configured,
        "loggedIn": bool(logged_in_user),
        "username": logged_in_user or "",
        "authRequired": is_api_auth_required(settings, key_store),
        "keySummary": key_store.get_summary(),
        "cacheStats": cache.get_stats(),
        "timezone": settings.timezone,
    }


@router.post("/api/v1/admin/setup")
async def admin_setup(payload: AdminSetupRequest, request: Request, response: Response) -> dict:
    settings: Settings = request.app.state.settings
    admin_store: AdminAuthStore = request.app.state.admin_store

    if admin_store.is_configured(settings):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="管理员账号已初始化，请直接登录",
        )
    try:
        username = admin_store.setup_or_update(payload.username, payload.password)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    session_token = admin_store.create_session_token(username)
    _set_session_cookie(response, session_token)
    return {
        "ok": True,
        "username": username,
        "sessionToken": session_token,
        "message": "管理员账号初始化成功",
    }


@router.post("/api/v1/admin/login")
async def admin_login(payload: AdminLoginRequest, request: Request, response: Response) -> dict:
    settings: Settings = request.app.state.settings
    admin_store: AdminAuthStore = request.app.state.admin_store

    if not admin_store.is_configured(settings):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="管理员账号尚未初始化",
        )
    if not admin_store.verify_credentials(payload.username, payload.password, settings):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="账号或密码错误",
        )
    username = admin_store.get_username(settings)
    session_token = admin_store.create_session_token(username)
    _set_session_cookie(response, session_token)
    return {
        "ok": True,
        "username": username,
        "sessionToken": session_token,
        "message": "登录成功",
    }


@router.post("/api/v1/admin/logout")
async def admin_logout(response: Response) -> dict:
    response.delete_cookie(key=ADMIN_SESSION_COOKIE, path="/")
    return {"ok": True}


@router.post("/api/v1/admin/account")
async def admin_update_account(
    payload: AdminAccountUpdateRequest,
    request: Request,
    response: Response,
    current_user: str = Depends(require_admin_auth),
) -> dict:
    settings: Settings = request.app.state.settings
    admin_store: AdminAuthStore = request.app.state.admin_store

    if not admin_store.verify_credentials(current_user, payload.currentPassword, settings):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="当前密码不正确")

    try:
        new_username = admin_store.setup_or_update(payload.newUsername, payload.newPassword)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    session_token = admin_store.create_session_token(new_username)
    _set_session_cookie(response, session_token)
    return {
        "ok": True,
        "username": new_username,
        "sessionToken": session_token,
        "message": "登录账号与密码已更新",
    }


@router.get("/api/v1/admin/keys", dependencies=[Depends(require_admin_auth)])
async def list_api_keys(request: Request) -> dict:
    settings: Settings = request.app.state.settings
    key_store: ApiKeyStore = request.app.state.key_store
    return {
        "ok": True,
        "keys": key_store.list_keys(),
        "summary": key_store.get_summary(),
        "hasMasterEnvKey": bool((settings.api_key or "").strip()),
        "timezone": settings.timezone,
    }


@router.post("/api/v1/admin/keys/batch", dependencies=[Depends(require_admin_auth)])
async def batch_create_api_keys(payload: BatchKeysCreateRequest, request: Request) -> dict:
    key_store: ApiKeyStore = request.app.state.key_store
    created = key_store.batch_create(
        count=payload.count,
        daily_limit=payload.dailyLimit,
        prefix=payload.prefix,
    )
    return {
        "ok": True,
        "created": created,
        "summary": key_store.get_summary(),
        "message": f"已成功生成 {len(created)} 个 API Key",
    }


@router.patch("/api/v1/admin/keys/{key_id}", dependencies=[Depends(require_admin_auth)])
async def update_api_key(key_id: str, payload: KeyUpdateRequest, request: Request) -> dict:
    key_store: ApiKeyStore = request.app.state.key_store
    updated = key_store.update_key(
        key_id,
        name=payload.name,
        daily_limit=payload.dailyLimit,
        enabled=payload.enabled,
    )
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API Key 不存在")
    return {"ok": True, "key": updated, "summary": key_store.get_summary()}


@router.post("/api/v1/admin/keys/{key_id}/reset", dependencies=[Depends(require_admin_auth)])
async def reset_api_key_usage(key_id: str, request: Request) -> dict:
    key_store: ApiKeyStore = request.app.state.key_store
    updated = key_store.reset_usage(key_id)
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API Key 不存在")
    return {"ok": True, "key": updated, "summary": key_store.get_summary()}


@router.delete("/api/v1/admin/keys/{key_id}", dependencies=[Depends(require_admin_auth)])
async def delete_api_key(key_id: str, request: Request) -> dict:
    key_store: ApiKeyStore = request.app.state.key_store
    ok = key_store.delete_key(key_id)
    if not ok:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API Key 不存在")
    return {"ok": True, "summary": key_store.get_summary()}


@router.get("/api/v1/admin/config", dependencies=[Depends(require_admin_auth)])
async def get_admin_config(request: Request) -> dict:
    settings: Settings = request.app.state.settings
    cache: FileCache = request.app.state.cache
    config_data = {field: getattr(settings, field) for field in EDITABLE_FIELDS}
    return {
        "ok": True,
        "config": config_data,
        "cacheStats": cache.get_stats(),
    }


@router.post("/api/v1/admin/config", dependencies=[Depends(require_admin_auth)])
@router.put("/api/v1/admin/config", dependencies=[Depends(require_admin_auth)])
async def update_admin_config(payload: AdminConfigUpdate, request: Request) -> dict:
    current: Settings = request.app.state.settings
    cache: FileCache = request.app.state.cache

    updates = payload.model_dump(exclude_none=True)
    for str_field in ("unpaywall_email", "elsevier_api_key", "cache_dir"):
        if str_field in updates and isinstance(updates[str_field], str):
            updates[str_field] = updates[str_field].strip()

    existing_overrides = load_runtime_overrides(current.runtime_config_path)
    existing_overrides.update(updates)

    merged_dict = current.model_dump()
    merged_dict.update(existing_overrides)
    updated_settings = Settings.model_validate(merged_dict)

    target_cache_dir = updated_settings.resolved_cache_dir
    if target_cache_dir.resolve() != cache.cache_dir.resolve():
        try:
            new_cache = FileCache(target_cache_dir, ttl_hours=updated_settings.cache_ttl_hours)
            probe = new_cache.files_dir / ".write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
        except OSError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"缓存路径不可写或无效 ({target_cache_dir}): {exc}",
            )
        cache = new_cache
        request.app.state.cache = cache
        request.app.state.service.cache = cache
    else:
        cache.ttl_seconds = max(0, updated_settings.cache_ttl_hours) * 3600

    save_runtime_overrides(current.runtime_config_path, existing_overrides)

    request.app.state.settings = updated_settings
    request.app.state.service.settings = updated_settings

    if current.use_curl_cffi != updated_settings.use_curl_cffi and getattr(request.app.state, "manage_http_client", False):
        old_client: HttpClient = request.app.state.http_client
        new_client = HttpClient(updated_settings)
        request.app.state.http_client = new_client
        request.app.state.service.http_client = new_client
        await old_client.close()

    warning = ""
    if Path("/.dockerenv").exists() and updated_settings.cache_dir:
        resolved_str = str(target_cache_dir.resolve())
        if not _is_container_path_mounted(resolved_str):
            warning = (
                f"已保存（{resolved_str}），但注意当前在 Docker 内运行：该路径未挂载到宿主机，"
                "建议填 /app/cache（对应宿主机 HOST_CACHE_DIR）或 /app/data/..."
            )

    return {
        "ok": True,
        "message": "设置已保存并立即生效",
        "warning": warning,
        "config": {field: getattr(updated_settings, field) for field in EDITABLE_FIELDS},
        "cacheStats": cache.get_stats(),
    }


@router.post("/api/v1/admin/cache/clear", dependencies=[Depends(require_admin_auth)])
async def clear_admin_cache(request: Request) -> dict:
    cache: FileCache = request.app.state.cache
    removed = cache.clear_all()
    return {
        "ok": True,
        "removed": removed,
        "cacheStats": cache.get_stats(),
    }
