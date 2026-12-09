from __future__ import annotations

import html as html_lib
import re
from dataclasses import dataclass, field
from typing import Iterable, Optional
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from app.detector import infer_ext_from_url, is_excluded_non_si


@dataclass
class CandidateUrl:
    url: str
    ext: str = "pdf"
    label: str = ""
    source: str = "html"


@dataclass
class ExtractionResult:
    full_text_urls: list[str] = field(default_factory=list)
    si_candidates: list[CandidateUrl] = field(default_factory=list)


def resolve_abs_url(href: str, base_url: str) -> Optional[str]:
    raw = html_lib.unescape((href or "").strip())
    if not raw or raw.startswith("#") or re.match(r"^(?:javascript|mailto|data):", raw, re.I):
        return None
    try:
        resolved = urljoin(base_url, raw)
        parsed = urlparse(resolved)
        if parsed.scheme not in ("http", "https"):
            return None
        return resolved
    except Exception:
        return None


def parse_soup(html: str) -> Optional[BeautifulSoup]:
    if not html:
        return None
    try:
        return BeautifulSoup(html, "lxml")
    except Exception:
        return BeautifulSoup(html, "html.parser")


def extract_meta_values(soup: Optional[BeautifulSoup], names: Iterable[str]) -> list[str]:
    if soup is None:
        return []
    vals: list[str] = []
    seen: set[str] = set()
    name_set = {n.lower() for n in names}
    for meta in soup.find_all("meta"):
        m_name = (meta.get("name") or meta.get("property") or "").strip().lower()
        if m_name in name_set:
            content = (meta.get("content") or "").strip()
            if content and content not in seen:
                seen.add(content)
                vals.append(content)
    return vals


def dedup_urls(urls: Iterable[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for u in urls:
        if not u:
            continue
        key = u.split("#", 1)[0].strip()
        if key and key not in seen:
            seen.add(key)
            out.append(u)
    return out


def pick_si_candidates(
    candidates: Iterable[CandidateUrl],
    *,
    allow_word: bool = True,
    exclude_non_si: bool = True,
) -> list[CandidateUrl]:
    deduped: list[CandidateUrl] = []
    seen: set[str] = set()

    for c in candidates:
        if not c.url:
            continue
        key = c.url.split("#", 1)[0].strip()
        if key in seen:
            continue
        if exclude_non_si and is_excluded_non_si(f"{c.label} {c.url}"):
            continue
        ext = (c.ext or "").lower().lstrip(".")
        if ext not in ("pdf", "docx", "doc"):
            ext = infer_ext_from_url(c.url, c.label) or ""
        if ext not in ("pdf", "docx", "doc"):
            continue
        if ext in ("docx", "doc") and not allow_word:
            continue
        seen.add(key)
        deduped.append(CandidateUrl(url=c.url, ext=ext, label=c.label, source=c.source))

    pdfs = [c for c in deduped if c.ext == "pdf"]
    if pdfs:
        return pdfs
    return [c for c in deduped if c.ext in ("docx", "doc")]
