from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional


SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,160}$")


@dataclass
class CachedArtifact:
    filename: str
    ext: str
    title: str
    source_url: str = ""
    size_bytes: int = 0
    created_at: float = field(default_factory=time.time)


@dataclass
class PaperCacheRecord:
    paper_key: str
    publisher: str = "unknown"
    full_text: Optional[CachedArtifact] = None
    si_list: list[CachedArtifact] = field(default_factory=list)
    updated_at: float = field(default_factory=time.time)


def make_paper_key(doi: str = "", url: str = "", title: str = "") -> str:
    raw = (doi or "").strip().lower()
    if not raw:
        raw = (url or "").strip()
    if not raw:
        raw = (title or "").strip().lower()
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


class FileCache:
    def __init__(self, cache_dir: Path, ttl_hours: int = 168) -> None:
        self.cache_dir = Path(cache_dir)
        self.meta_dir = self.cache_dir / "meta"
        self.files_dir = self.cache_dir / "files"
        self.ttl_seconds = max(0, ttl_hours) * 3600
        self.ensure_dirs()

    def ensure_dirs(self) -> None:
        self.meta_dir.mkdir(parents=True, exist_ok=True)
        self.files_dir.mkdir(parents=True, exist_ok=True)

    def _meta_path(self, paper_key: str) -> Path:
        return self.meta_dir / f"{paper_key}.json"

    def _is_expired(self, ts: float) -> bool:
        if self.ttl_seconds <= 0:
            return False
        return (time.time() - ts) > self.ttl_seconds

    def get_file_path(self, filename: str) -> Optional[Path]:
        if not filename or not SAFE_FILENAME_RE.match(filename):
            return None
        candidate = (self.files_dir / filename).resolve()
        try:
            candidate.relative_to(self.files_dir.resolve())
        except ValueError:
            return None
        if not candidate.is_file():
            return None
        if self._is_expired(candidate.stat().st_mtime):
            try:
                candidate.unlink(missing_ok=True)
            except OSError:
                pass
            return None
        return candidate

    def read_file_bytes(self, filename: str) -> Optional[bytes]:
        path = self.get_file_path(filename)
        if not path:
            return None
        try:
            return path.read_bytes()
        except OSError:
            return None

    def store_bytes(
        self,
        paper_key: str,
        kind: str,
        index: int,
        ext: str,
        data: bytes,
        title: str,
        source_url: str = "",
    ) -> CachedArtifact:
        self.ensure_dirs()
        safe_ext = re.sub(r"[^a-z0-9]", "", ext.lower()) or "pdf"
        content_hash = hashlib.sha256(data).hexdigest()[:10]
        filename = f"{paper_key}_{kind}_{index}_{content_hash}.{safe_ext}"
        dest = self.files_dir / filename
        dest.write_bytes(data)
        try:
            dest.chmod(0o644)
        except OSError:
            pass
        return CachedArtifact(
            filename=filename,
            ext=safe_ext,
            title=title,
            source_url=source_url,
            size_bytes=len(data),
            created_at=time.time(),
        )

    def load_paper(self, paper_key: str) -> Optional[PaperCacheRecord]:
        meta_path = self._meta_path(paper_key)
        if not meta_path.is_file():
            return None
        try:
            raw = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            return None

        updated_at = float(raw.get("updated_at") or 0)
        if self._is_expired(updated_at):
            try:
                meta_path.unlink(missing_ok=True)
            except OSError:
                pass
            return None

        ft_raw = raw.get("full_text")
        ft: Optional[CachedArtifact] = None
        if isinstance(ft_raw, dict) and ft_raw.get("filename"):
            if self.get_file_path(ft_raw["filename"]):
                ft = CachedArtifact(**ft_raw)

        si_list: list[CachedArtifact] = []
        for item in raw.get("si_list") or []:
            if isinstance(item, dict) and item.get("filename"):
                if self.get_file_path(item["filename"]):
                    si_list.append(CachedArtifact(**item))

        if not ft and not si_list:
            return None

        return PaperCacheRecord(
            paper_key=paper_key,
            publisher=str(raw.get("publisher") or "unknown"),
            full_text=ft,
            si_list=si_list,
            updated_at=updated_at,
        )

    def save_paper(self, record: PaperCacheRecord) -> None:
        self.ensure_dirs()
        record.updated_at = time.time()
        payload = {
            "paper_key": record.paper_key,
            "publisher": record.publisher,
            "full_text": asdict(record.full_text) if record.full_text else None,
            "si_list": [asdict(item) for item in record.si_list],
            "updated_at": record.updated_at,
        }
        self._meta_path(record.paper_key).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def cleanup_expired(self) -> int:
        if self.ttl_seconds <= 0:
            return 0
        removed = 0
        now = time.time()
        for folder in (self.files_dir, self.meta_dir):
            if not folder.is_dir():
                continue
            for p in folder.iterdir():
                if not p.is_file():
                    continue
                try:
                    if (now - p.stat().st_mtime) > self.ttl_seconds:
                        p.unlink(missing_ok=True)
                        removed += 1
                except OSError:
                    pass
        return removed

    def get_stats(self) -> dict[str, int]:
        papers = 0
        files = 0
        total_bytes = 0
        if self.meta_dir.is_dir():
            papers = sum(1 for p in self.meta_dir.iterdir() if p.is_file() and p.suffix == ".json")
        if self.files_dir.is_dir():
            for p in self.files_dir.iterdir():
                if p.is_file():
                    files += 1
                    try:
                        total_bytes += p.stat().st_size
                    except OSError:
                        pass
        return {
            "papers": papers,
            "files": files,
            "totalBytes": total_bytes,
            "cacheDir": str(self.cache_dir.resolve()),
        }

    def clear_all(self) -> int:
        removed = 0
        for folder in (self.files_dir, self.meta_dir):
            if not folder.is_dir():
                continue
            for p in folder.iterdir():
                if not p.is_file():
                    continue
                try:
                    p.unlink(missing_ok=True)
                    removed += 1
                except OSError:
                    pass
        return removed
