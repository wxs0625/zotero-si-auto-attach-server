from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Literal
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

EDITABLE_FIELDS = (
    "response_mode",
    "unpaywall_email",
    "elsevier_api_key",
    "use_curl_cffi",
    "allow_word_si",
    "exclude_non_si",
    "max_si_files",
    "cache_dir",
    "cache_ttl_hours",
    "allow_registration",
    "default_daily_limit",
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    host: str = "0.0.0.0"
    port: int = 8010
    workers: int = 1
    log_level: str = "INFO"

    # Legacy single master key (still supported if configured in .env)
    api_key: str = ""
    admin_username: str = ""
    admin_password: str = ""
    timezone: str = "Asia/Shanghai"
    allow_registration: bool = True
    default_daily_limit: int = 10

    response_mode: Literal["url", "base64"] = "url"

    data_dir: Path = Path("./data")
    cache_dir: str = ""
    cache_ttl_hours: int = 168
    max_download_mb: int = 200

    upstream_proxy: str = ""
    request_timeout: float = 30.0
    use_curl_cffi: bool = True
    cookies_file: str = ""
    ezproxy_prefix: str = ""

    unpaywall_email: str = ""
    elsevier_api_key: str = ""

    allow_word_si: bool = True
    exclude_non_si: bool = True
    max_si_files: int = Field(default=3, ge=1, le=20)

    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    )

    @property
    def resolved_cache_dir(self) -> Path:
        custom = (self.cache_dir or "").strip()
        if custom:
            return Path(custom)
        return self.data_dir / "cache"

    @property
    def runtime_config_path(self) -> Path:
        return self.data_dir / "runtime_config.json"

    @property
    def admin_auth_path(self) -> Path:
        return self.data_dir / "admin_auth.json"

    @property
    def api_keys_path(self) -> Path:
        return self.data_dir / "api_keys.json"

    @property
    def session_secret_path(self) -> Path:
        return self.data_dir / ".session_secret"

    @property
    def max_download_bytes(self) -> int:
        return max(1, self.max_download_mb) * 1024 * 1024


def load_runtime_overrides(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if k in EDITABLE_FIELDS}
    except Exception as exc:
        logger.warning("Failed to load runtime config %s: %s", path, exc)
    return {}


def save_runtime_overrides(path: Path, overrides: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    clean = {k: v for k, v in overrides.items() if k in EDITABLE_FIELDS}
    path.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def apply_runtime_overrides(settings: Settings) -> Settings:
    overrides = load_runtime_overrides(settings.runtime_config_path)
    if not overrides:
        return settings
    merged = settings.model_dump()
    merged.update(overrides)
    return Settings.model_validate(merged)


def get_settings() -> Settings:
    return apply_runtime_overrides(Settings())
