from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.responses import FileResponse

from app import __version__
from app.admin import router as admin_router
from app.auth import check_client_token, extract_token, is_api_auth_required, require_api_key
from app.cache import FileCache, make_paper_key
from app.config import Settings, apply_runtime_overrides, get_settings
from app.detector import mime_type_for_ext, normalize_doi
from app.http_client import HttpClient
from app.key_store import AdminAuthStore, ApiKeyStore
from app.schemas import FetchRequest, FetchResponse, HealthResponse
from app.service import PaperFetchService


fetch_logger = logging.getLogger("app.fetch")


def create_app(
    settings: Optional[Settings] = None,
    http_client: Optional[HttpClient] = None,
) -> FastAPI:
    cfg = apply_runtime_overrides(settings) if settings is not None else get_settings()

    logging.basicConfig(
        level=getattr(logging, cfg.log_level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        active_cfg = apply_runtime_overrides(cfg)
        cache = FileCache(active_cfg.resolved_cache_dir, ttl_hours=active_cfg.cache_ttl_hours)
        cache.cleanup_expired()
        admin_store = AdminAuthStore(
            auth_path=active_cfg.admin_auth_path,
            secret_path=active_cfg.session_secret_path,
            tz_name=active_cfg.timezone,
        )
        key_store = ApiKeyStore(
            keys_path=active_cfg.api_keys_path,
            tz_name=active_cfg.timezone,
        )
        client = http_client or HttpClient(active_cfg)
        service = PaperFetchService(settings=active_cfg, cache=cache, http_client=client)

        app.state.settings = active_cfg
        app.state.cache = cache
        app.state.admin_store = admin_store
        app.state.key_store = key_store
        app.state.http_client = client
        app.state.manage_http_client = http_client is None
        app.state.service = service
        try:
            yield
        finally:
            if app.state.manage_http_client and app.state.http_client is not None:
                await app.state.http_client.close()

    app = FastAPI(
        title="Zotero SI Auto-Attach Server",
        version=__version__,
        description="Remote fallback download service for zotero-si-auto-attach (v1.1.0+)",
        lifespan=lifespan,
    )

    app.state.settings = cfg
    app.include_router(admin_router)

    async def _health_handler(
        request: Request,
        authorization: Optional[str] = Header(default=None),
        x_api_key: Optional[str] = Header(default=None),
    ) -> HealthResponse:
        active_settings: Settings = request.app.state.settings
        key_store: ApiKeyStore = request.app.state.key_store
        auth_req = is_api_auth_required(active_settings, key_store)
        if not auth_req:
            authed = True
        else:
            provided = extract_token(authorization=authorization, x_api_key=x_api_key)
            valid, enabled = check_client_token(provided, active_settings, key_store)
            authed = valid and enabled
        return HealthResponse(
            ok=True,
            service="si-auto-attach-server",
            version=__version__,
            authRequired=auth_req,
            authenticated=authed,
        )

    @app.get("/api/v1/health", response_model=HealthResponse, tags=["health"])
    async def health_v1(
        request: Request,
        authorization: Optional[str] = Header(default=None),
        x_api_key: Optional[str] = Header(default=None),
    ) -> HealthResponse:
        return await _health_handler(request, authorization, x_api_key)

    @app.get("/health", response_model=HealthResponse, tags=["health"])
    async def health_root(
        request: Request,
        authorization: Optional[str] = Header(default=None),
        x_api_key: Optional[str] = Header(default=None),
    ) -> HealthResponse:
        return await _health_handler(request, authorization, x_api_key)

    @app.get("/ping", response_model=HealthResponse, tags=["health"])
    async def ping(
        request: Request,
        authorization: Optional[str] = Header(default=None),
        x_api_key: Optional[str] = Header(default=None),
    ) -> HealthResponse:
        return await _health_handler(request, authorization, x_api_key)

    @app.post(
        "/api/v1/fetch",
        response_model=FetchResponse,
        tags=["fetch"],
    )
    async def fetch_paper(
        req: FetchRequest,
        request: Request,
        client_token: Optional[str] = Depends(require_api_key),
    ) -> FetchResponse:
        key_store: ApiKeyStore = request.app.state.key_store
        service: PaperFetchService = request.app.state.service

        clean_doi = normalize_doi(req.doi)
        paper_key = make_paper_key(doi=clean_doi, url=req.url, title=req.title)

        if client_token:
            allowed, reason = key_store.check_quota(client_token, paper_key)
            if not allowed:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail=reason,
                )

        result = await service.fetch(req)
        fetch_logger.info(
            "fetch doi=%s pub=%s needFT=%s needSI=%s -> ok=%s ft=%s si=%d cached=%s msg=%s",
            clean_doi or "-",
            result.publisher,
            req.needFullText,
            req.needSi,
            result.ok,
            result.fullText is not None,
            len(result.si),
            result.cached,
            result.message,
        )
        if client_token and result.ok:
            key_store.record_paper_download(client_token, paper_key)
        return result

    @app.get(
        "/files/{filename}",
        dependencies=[Depends(require_api_key)],
        tags=["files"],
    )
    async def download_cached_file(filename: str, request: Request) -> FileResponse:
        cache: FileCache = request.app.state.cache
        file_path = cache.get_file_path(filename)
        if file_path is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="File not found or expired",
            )
        media_type = mime_type_for_ext(file_path.suffix)
        return FileResponse(
            path=file_path,
            media_type=media_type,
            filename=filename,
        )

    return app


app = create_app()
