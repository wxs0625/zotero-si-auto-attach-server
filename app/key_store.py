from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from app.config import Settings

logger = logging.getLogger(__name__)


def _today_str(tz_name: str = "Asia/Shanghai") -> str:
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = ZoneInfo("UTC")
    return datetime.now(tz).strftime("%Y-%m-%d")


def _now_iso(tz_name: str = "Asia/Shanghai") -> str:
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = ZoneInfo("UTC")
    return datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S")


def _hash_password(password: str, salt_hex: Optional[str] = None) -> tuple[str, str]:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200_000)
    return dk.hex(), salt.hex()


class AdminAuthStore:
    def __init__(self, auth_path: Path, secret_path: Path, tz_name: str = "Asia/Shanghai") -> None:
        self.auth_path = Path(auth_path)
        self.secret_path = Path(secret_path)
        self.tz_name = tz_name
        self._lock = threading.Lock()
        self._secret = self._load_or_create_secret()

    def _load_or_create_secret(self) -> bytes:
        self.secret_path.parent.mkdir(parents=True, exist_ok=True)
        if self.secret_path.is_file():
            raw = self.secret_path.read_text(encoding="utf-8").strip()
            if raw:
                return raw.encode("utf-8")
        new_secret = secrets.token_hex(32)
        self.secret_path.write_text(new_secret, encoding="utf-8")
        try:
            self.secret_path.chmod(0o600)
        except OSError:
            pass
        return new_secret.encode("utf-8")

    def _read_auth(self) -> Optional[dict]:
        if not self.auth_path.is_file():
            return None
        try:
            data = json.loads(self.auth_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("username") and data.get("password_hash"):
                return data
        except Exception as exc:
            logger.warning("Failed to read admin auth file: %s", exc)
        return None

    def is_configured(self, settings: Settings) -> bool:
        if self._read_auth() is not None:
            return True
        return bool((settings.admin_password or "").strip())

    def get_username(self, settings: Settings) -> str:
        stored = self._read_auth()
        if stored:
            return str(stored["username"])
        if (settings.admin_password or "").strip():
            return (settings.admin_username or "").strip() or "admin"
        return ""

    def setup_or_update(self, username: str, password: str) -> str:
        uname = (username or "").strip()
        if len(uname) < 2:
            raise ValueError("登录账号至少需要 2 个字符")
        if len(password or "") < 4:
            raise ValueError("登录密码至少需要 4 个字符")

        pw_hash, salt = _hash_password(password)
        payload = {
            "username": uname,
            "password_hash": pw_hash,
            "salt": salt,
            "updated_at": _now_iso(self.tz_name),
        }
        with self._lock:
            self.auth_path.parent.mkdir(parents=True, exist_ok=True)
            self.auth_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            try:
                self.auth_path.chmod(0o600)
            except OSError:
                pass
        return uname

    def verify_credentials(self, username: str, password: str, settings: Settings) -> bool:
        uname = (username or "").strip()
        stored = self._read_auth()
        if stored is not None:
            if not secrets.compare_digest(uname.encode("utf-8"), str(stored["username"]).encode("utf-8")):
                return False
            calc_hash, _ = _hash_password(password or "", str(stored["salt"]))
            return secrets.compare_digest(calc_hash, str(stored["password_hash"]))

        env_pw = (settings.admin_password or "").strip()
        if env_pw:
            env_user = (settings.admin_username or "").strip() or "admin"
            return secrets.compare_digest(uname.encode("utf-8"), env_user.encode("utf-8")) and secrets.compare_digest(
                (password or "").encode("utf-8"), env_pw.encode("utf-8")
            )
        return False

    def create_session_token(self, username: str, ttl_seconds: int = 86400 * 7) -> str:
        exp = int(time.time()) + ttl_seconds
        payload_dict = {"u": username, "exp": exp}
        raw = base64.urlsafe_b64encode(json.dumps(payload_dict, separators=(",", ":")).encode("utf-8")).decode("ascii")
        sig = hmac.new(self._secret, raw.encode("ascii"), hashlib.sha256).hexdigest()
        return f"{raw}.{sig}"

    def verify_session_token(self, token: str, settings: Settings) -> Optional[str]:
        if not token or "." not in token:
            return None
        try:
            raw, sig = token.rsplit(".", 1)
            expected_sig = hmac.new(self._secret, raw.encode("ascii"), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(sig, expected_sig):
                return None
            data = json.loads(base64.urlsafe_b64decode(raw.encode("ascii")).decode("utf-8"))
            if int(data.get("exp", 0)) < int(time.time()):
                return None
            username = str(data.get("u") or "")
            current_username = self.get_username(settings)
            if not current_username or not secrets.compare_digest(username, current_username):
                return None
            return username
        except Exception:
            return None


@dataclass
class ApiKeyEntry:
    id: str
    key: str
    name: str
    daily_limit: int = 20
    enabled: bool = True
    created_at: str = ""
    usage_date: str = ""
    usage_count: int = 0
    usage_papers: list[str] = field(default_factory=list)
    zotero_user_id: str = ""
    zotero_username: str = ""
    source: str = "manual"


class ApiKeyStore:
    def __init__(self, keys_path: Path, tz_name: str = "Asia/Shanghai") -> None:
        self.keys_path = Path(keys_path)
        self.tz_name = tz_name
        self._lock = threading.Lock()
        self._entries: list[ApiKeyEntry] = []
        self._load()

    def _load(self) -> None:
        if not self.keys_path.is_file():
            self._entries = []
            return
        try:
            raw = json.loads(self.keys_path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                loaded: list[ApiKeyEntry] = []
                for item in raw:
                    if isinstance(item, dict) and item.get("id") and item.get("key"):
                        loaded.append(
                            ApiKeyEntry(
                                id=str(item["id"]),
                                key=str(item["key"]),
                                name=str(item.get("name") or item["id"]),
                                daily_limit=max(0, int(item.get("daily_limit", 20))),
                                enabled=bool(item.get("enabled", True)),
                                created_at=str(item.get("created_at") or ""),
                                usage_date=str(item.get("usage_date") or ""),
                                usage_count=max(0, int(item.get("usage_count", 0))),
                                usage_papers=list(item.get("usage_papers") or []),
                                zotero_user_id=str(item.get("zotero_user_id") or ""),
                                zotero_username=str(item.get("zotero_username") or ""),
                                source=str(item.get("source") or ("zotero" if item.get("zotero_user_id") else "manual")),
                            )
                        )
                self._entries = loaded
        except Exception as exc:
            logger.warning("Failed to load api_keys.json: %s", exc)
            self._entries = []

    def _save_locked(self) -> None:
        self.keys_path.parent.mkdir(parents=True, exist_ok=True)
        payload = [asdict(e) for e in self._entries]
        tmp_path = self.keys_path.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp_path.replace(self.keys_path)
        try:
            self.keys_path.chmod(0o600)
        except OSError:
            pass

    def _rollover_if_needed(self, entry: ApiKeyEntry) -> bool:
        today = _today_str(self.tz_name)
        if entry.usage_date != today:
            entry.usage_date = today
            entry.usage_count = 0
            entry.usage_papers = []
            return True
        return False

    def has_any_keys(self) -> bool:
        with self._lock:
            return len(self._entries) > 0

    def list_keys(self) -> list[dict]:
        with self._lock:
            changed = False
            out: list[dict] = []
            for e in self._entries:
                if self._rollover_if_needed(e):
                    changed = True
                out.append(
                    {
                        "id": e.id,
                        "key": e.key,
                        "name": e.name,
                        "dailyLimit": e.daily_limit,
                        "enabled": e.enabled,
                        "createdAt": e.created_at,
                        "usageDate": e.usage_date,
                        "usageCount": e.usage_count,
                        "zoteroUserId": e.zotero_user_id,
                        "zoteroUsername": e.zotero_username,
                        "source": e.source,
                    }
                )
            if changed:
                self._save_locked()
            return out

    def find_by_token(self, token: str) -> Optional[ApiKeyEntry]:
        if not token:
            return None
        with self._lock:
            for e in self._entries:
                if secrets.compare_digest(e.key.encode("utf-8"), token.encode("utf-8")):
                    return ApiKeyEntry(
                        id=e.id,
                        key=e.key,
                        name=e.name,
                        daily_limit=e.daily_limit,
                        enabled=e.enabled,
                        created_at=e.created_at,
                        usage_date=e.usage_date,
                        usage_count=e.usage_count,
                        usage_papers=list(e.usage_papers),
                        zotero_user_id=e.zotero_user_id,
                        zotero_username=e.zotero_username,
                        source=e.source,
                    )
        return None

    def find_by_zotero_user_id(self, user_id: str) -> Optional[ApiKeyEntry]:
        if not user_id:
            return None
        clean_id = str(user_id).strip()
        with self._lock:
            for e in self._entries:
                if e.zotero_user_id and e.zotero_user_id == clean_id:
                    self._rollover_if_needed(e)
                    return e
        return None

    def register_or_get_zotero_user(
        self,
        user_id: str,
        username: str,
        default_daily_limit: int = 20,
    ) -> tuple[ApiKeyEntry, bool]:
        clean_id = str(user_id).strip()
        clean_username = str(username or clean_id).strip()
        if not clean_id:
            raise ValueError("Zotero User ID 不能为空")

        with self._lock:
            # 1. Match by immutable numeric Zotero User ID (strictly 1:1)
            for e in self._entries:
                if e.zotero_user_id and e.zotero_user_id.strip() == clean_id:
                    self._rollover_if_needed(e)
                    if clean_username and e.zotero_username != clean_username:
                        e.zotero_username = clean_username
                        e.name = f"zotero-{clean_username}"
                    self._save_locked()
                    return e, False

            # 2. Secondary match by normalized Zotero Username to prevent duplicates
            if clean_username:
                for e in self._entries:
                    if e.zotero_username and e.zotero_username.strip().lower() == clean_username.lower():
                        self._rollover_if_needed(e)
                        if not e.zotero_user_id:
                            e.zotero_user_id = clean_id
                        self._save_locked()
                        return e, False

            # 3. Create strictly one new entry if no record exists for this Zotero account
            entry = ApiKeyEntry(
                id=uuid.uuid4().hex[:12],
                key=f"sia_{secrets.token_hex(16)}",
                name=f"zotero-{clean_username}",
                daily_limit=max(0, int(default_daily_limit)),
                enabled=True,
                created_at=_now_iso(self.tz_name),
                usage_date=_today_str(self.tz_name),
                usage_count=0,
                usage_papers=[],
                zotero_user_id=clean_id,
                zotero_username=clean_username,
                source="zotero",
            )
            self._entries.insert(0, entry)
            self._save_locked()
            return entry, True

    def batch_create(self, count: int, daily_limit: int, prefix: str = "user") -> list[dict]:
        safe_count = max(1, min(100, int(count)))
        safe_limit = max(0, int(daily_limit))
        clean_prefix = (prefix or "user").strip() or "user"
        now_iso = _now_iso(self.tz_name)
        today = _today_str(self.tz_name)

        created: list[dict] = []
        with self._lock:
            existing_count = len(self._entries)
            for i in range(1, safe_count + 1):
                seq = existing_count + i
                entry = ApiKeyEntry(
                    id=uuid.uuid4().hex[:12],
                    key=f"sia_{secrets.token_hex(16)}",
                    name=f"{clean_prefix}-{seq:02d}" if safe_count > 1 else clean_prefix,
                    daily_limit=safe_limit,
                    enabled=True,
                    created_at=now_iso,
                    usage_date=today,
                    usage_count=0,
                    usage_papers=[],
                )
                self._entries.insert(0, entry)
                created.append(
                    {
                        "id": entry.id,
                        "key": entry.key,
                        "name": entry.name,
                        "dailyLimit": entry.daily_limit,
                        "enabled": entry.enabled,
                        "createdAt": entry.created_at,
                        "usageDate": entry.usage_date,
                        "usageCount": entry.usage_count,
                    }
                )
            self._save_locked()
        return created

    def update_key(
        self,
        key_id: str,
        *,
        name: Optional[str] = None,
        daily_limit: Optional[int] = None,
        enabled: Optional[bool] = None,
    ) -> Optional[dict]:
        with self._lock:
            for e in self._entries:
                if e.id == key_id:
                    self._rollover_if_needed(e)
                    if name is not None:
                        e.name = name.strip() or e.name
                    if daily_limit is not None:
                        e.daily_limit = max(0, int(daily_limit))
                    if enabled is not None:
                        e.enabled = bool(enabled)
                    self._save_locked()
                    return {
                        "id": e.id,
                        "key": e.key,
                        "name": e.name,
                        "dailyLimit": e.daily_limit,
                        "enabled": e.enabled,
                        "createdAt": e.created_at,
                        "usageDate": e.usage_date,
                        "usageCount": e.usage_count,
                    }
        return None

    def reset_usage(self, key_id: str) -> Optional[dict]:
        with self._lock:
            for e in self._entries:
                if e.id == key_id:
                    e.usage_date = _today_str(self.tz_name)
                    e.usage_count = 0
                    e.usage_papers = []
                    self._save_locked()
                    return {
                        "id": e.id,
                        "key": e.key,
                        "name": e.name,
                        "dailyLimit": e.daily_limit,
                        "enabled": e.enabled,
                        "createdAt": e.created_at,
                        "usageDate": e.usage_date,
                        "usageCount": e.usage_count,
                    }
        return None

    def delete_key(self, key_id: str) -> bool:
        with self._lock:
            before = len(self._entries)
            self._entries = [e for e in self._entries if e.id != key_id]
            if len(self._entries) < before:
                self._save_locked()
                return True
        return False

    def check_quota(self, token: str, paper_key: str) -> tuple[bool, str]:
        with self._lock:
            for e in self._entries:
                if secrets.compare_digest(e.key.encode("utf-8"), token.encode("utf-8")):
                    if self._rollover_if_needed(e):
                        self._save_locked()
                    if not e.enabled:
                        return False, "API key is disabled"
                    if e.daily_limit > 0 and paper_key not in e.usage_papers and e.usage_count >= e.daily_limit:
                        return False, f"Daily paper download limit reached ({e.usage_count}/{e.daily_limit})"
                    return True, ""
        return True, ""

    def record_paper_download(self, token: str, paper_key: str) -> None:
        if not token or not paper_key:
            return
        with self._lock:
            for e in self._entries:
                if secrets.compare_digest(e.key.encode("utf-8"), token.encode("utf-8")):
                    self._rollover_if_needed(e)
                    if paper_key not in e.usage_papers:
                        e.usage_papers.append(paper_key)
                        e.usage_count = len(e.usage_papers)
                        self._save_locked()
                    return

    def get_summary(self) -> dict:
        with self._lock:
            changed = False
            active = 0
            today_downloads = 0
            for e in self._entries:
                if self._rollover_if_needed(e):
                    changed = True
                if e.enabled:
                    active += 1
                today_downloads += e.usage_count
            if changed:
                self._save_locked()
            zotero_count = sum(1 for e in self._entries if e.source == "zotero")
            manual_count = sum(1 for e in self._entries if e.source != "zotero")
            return {
                "totalKeys": len(self._entries),
                "activeKeys": active,
                "zoteroUsers": zotero_count,
                "manualKeys": manual_count,
                "todayDownloads": today_downloads,
            }
