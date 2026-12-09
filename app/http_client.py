from __future__ import annotations

import http.cookiejar
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from urllib.parse import quote

import httpx

from app.config import Settings

try:
    from curl_cffi.requests import AsyncSession as CurlAsyncSession
    HAS_CURL_CFFI = True
except Exception:
    CurlAsyncSession = None  # type: ignore[assignment]
    HAS_CURL_CFFI = False

logger = logging.getLogger(__name__)


@dataclass
class HttpResponse:
    url: str
    status_code: int
    headers: dict[str, str] = field(default_factory=dict)
    content: bytes = b""

    @property
    def text(self) -> str:
        encoding = "utf-8"
        ct = self.headers.get("content-type", "")
        if "charset=" in ct.lower():
            part = ct.lower().split("charset=", 1)[1].split(";", 1)[0].strip().strip("\"'")
            if part:
                encoding = part
        try:
            return self.content.decode(encoding, errors="replace")
        except LookupError:
            return self.content.decode("utf-8", errors="replace")

    def header(self, name: str, default: str = "") -> str:
        return self.headers.get(name.lower(), default)


def load_cookies_from_file(path_str: str) -> dict[str, str]:
    if not path_str:
        return {}
    path = Path(path_str)
    if not path.is_file():
        logger.warning("COOKIES_FILE does not exist: %s", path_str)
        return {}
    try:
        raw = path.read_text(encoding="utf-8").strip()
        if raw.startswith("{") or raw.startswith("["):
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return {str(k): str(v) for k, v in parsed.items()}
            if isinstance(parsed, list):
                out: dict[str, str] = {}
                for item in parsed:
                    if isinstance(item, dict) and item.get("name"):
                        out[str(item["name"])] = str(item.get("value", ""))
                return out
        cj = http.cookiejar.MozillaCookieJar()
        cj.load(str(path), ignore_discard=True, ignore_expires=True)
        return {c.name: c.value for c in cj}
    except Exception as exc:
        logger.warning("Failed to parse COOKIES_FILE %s: %s", path_str, exc)
        return {}


class HttpClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.cookies = load_cookies_from_file(settings.cookies_file)
        self._httpx_client: Optional[httpx.AsyncClient] = None
        self._curl_session: Optional[object] = None

    async def _get_httpx(self) -> httpx.AsyncClient:
        if self._httpx_client is None:
            kwargs: dict = {
                "follow_redirects": True,
                "timeout": httpx.Timeout(self.settings.request_timeout),
                "headers": {"User-Agent": self.settings.user_agent},
                "cookies": self.cookies or None,
                "verify": True,
            }
            if self.settings.upstream_proxy:
                kwargs["proxy"] = self.settings.upstream_proxy
            self._httpx_client = httpx.AsyncClient(**kwargs)
        return self._httpx_client

    async def _get_curl_session(self):
        if not HAS_CURL_CFFI or not self.settings.use_curl_cffi:
            return None
        if self._curl_session is None:
            kwargs: dict = {
                "impersonate": "chrome",
                "timeout": self.settings.request_timeout,
                "allow_redirects": True,
                "max_redirects": 10,
            }
            if self.settings.upstream_proxy:
                kwargs["proxies"] = {
                    "http": self.settings.upstream_proxy,
                    "https": self.settings.upstream_proxy,
                }
            self._curl_session = CurlAsyncSession(**kwargs)
        return self._curl_session

    def apply_ezproxy(self, url: str) -> str:
        prefix = (self.settings.ezproxy_prefix or "").strip()
        if not prefix or not url:
            return url
        if url.startswith(prefix):
            return url
        if "url=" in prefix:
            return f"{prefix}{quote(url, safe='')}"
        return f"{prefix.rstrip('/')}/{url}"

    def _build_headers(
        self,
        referer: str = "",
        accept: str = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        extra_headers: Optional[dict[str, str]] = None,
    ) -> dict[str, str]:
        headers = {
            "User-Agent": self.settings.user_agent,
            "Accept": accept,
            "Accept-Language": "en-US,en;q=0.9",
        }
        if referer:
            headers["Referer"] = referer
        if extra_headers:
            headers.update(extra_headers)
        return headers

    async def get(
        self,
        url: str,
        *,
        referer: str = "",
        accept: str = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        extra_headers: Optional[dict[str, str]] = None,
        use_ezproxy: bool = True,
        prefer_curl: bool = True,
    ) -> HttpResponse:
        target_url = self.apply_ezproxy(url) if use_ezproxy else url
        headers = self._build_headers(referer=referer, accept=accept, extra_headers=extra_headers)

        if prefer_curl:
            curl_sess = await self._get_curl_session()
            if curl_sess is not None:
                try:
                    resp = await curl_sess.get(
                        target_url,
                        headers=headers,
                        cookies=self.cookies or None,
                    )
                    content = bytes(resp.content or b"")
                    if len(content) > self.settings.max_download_bytes:
                        raise ValueError(f"Download exceeded max limit ({self.settings.max_download_mb} MB)")
                    norm_headers = {str(k).lower(): str(v) for k, v in dict(resp.headers).items()}
                    return HttpResponse(
                        url=str(resp.url or target_url),
                        status_code=int(resp.status_code),
                        headers=norm_headers,
                        content=content,
                    )
                except Exception as exc:
                    logger.debug("curl_cffi GET failed for %s (%s), falling back to httpx", target_url, exc)

        client = await self._get_httpx()
        resp = await client.get(target_url, headers=headers)
        content = bytes(resp.content or b"")
        if len(content) > self.settings.max_download_bytes:
            raise ValueError(f"Download exceeded max limit ({self.settings.max_download_mb} MB)")
        norm_headers = {str(k).lower(): str(v) for k, v in resp.headers.items()}
        return HttpResponse(
            url=str(resp.url),
            status_code=int(resp.status_code),
            headers=norm_headers,
            content=content,
        )

    async def head(
        self,
        url: str,
        *,
        referer: str = "",
        use_ezproxy: bool = True,
    ) -> HttpResponse:
        target_url = self.apply_ezproxy(url) if use_ezproxy else url
        headers = self._build_headers(referer=referer, accept="*/*")
        client = await self._get_httpx()
        resp = await client.head(target_url, headers=headers)
        norm_headers = {str(k).lower(): str(v) for k, v in resp.headers.items()}
        return HttpResponse(
            url=str(resp.url),
            status_code=int(resp.status_code),
            headers=norm_headers,
            content=b"",
        )

    async def close(self) -> None:
        if self._httpx_client is not None:
            await self._httpx_client.aclose()
            self._httpx_client = None
        if self._curl_session is not None:
            try:
                await self._curl_session.close()
            except Exception:
                pass
            self._curl_session = None
