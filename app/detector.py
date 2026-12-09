from __future__ import annotations

import re
from typing import Optional

MIN_VALID_BINARY_BYTES = 500

EXCLUDE_NON_SI_RE = re.compile(
    r"peer[\s_-]*review|reviewer[\s_-]*report|reporting[\s_-]*summary|"
    r"editorial[\s_-]*policy[\s_-]*checklist|transparent[\s_-]*peer[\s_-]*review|"
    r"description\s+of\s+additional\s+supplementary|"
    r"\b(?:video|movie|audio|dataset|source\s*data)\b|"
    r"\.(?:mp4|mov|avi|wmv|mkv|csv|xlsx?|zip|rar|7z|tar|gz|cif|xyz|pdb)\b|"
    r"combined\s+pdf\s+of\s+the\s+main\s+article\s+and\s+supplementary",
    re.IGNORECASE,
)

HTML_CHALLENGE_MARKERS = (
    "just a moment...",
    "checking your browser",
    "enable javascript and cookies to continue",
    "cf-browser-verification",
    "cloudflare",
    "captcha",
    "access denied",
    "institutional sign in",
    "shibboleth",
    "sciencedirect login",
    "get access",
    "purchase this article",
)

DOI_PATTERN = re.compile(r"10\.\d{4,9}/[^\s\"'<>]+")


def normalize_doi(doi: str) -> str:
    s = (doi or "").strip()
    s = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", s, flags=re.IGNORECASE)
    s = re.sub(r"^doi:\s*", "", s, flags=re.IGNORECASE)
    return s.strip()


def detect_publisher(url: str = "", doi: str = "", explicit: str = "") -> str:
    exp = (explicit or "").strip().lower()
    if exp and exp != "unknown":
        # Normalize client tags to canonical publisher identifiers
        if exp in {"sciencedirect", "elsevier"}:
            return "elsevier"
        if exp in {"acs", "acs-atypon"}:
            return "acs"
        if exp in {"rsc", "rsc-legacy"}:
            return "rsc"
        if exp in {"wiley", "nature", "springer", "cell", "science", "arxiv", "mdpi", "ieee"}:
            return exp

    s = f"{url or ''} {doi or ''}".lower()
    if "onlinelibrary.wiley.com" in s or "wiley.com" in s or "10.1002/" in s or "10.1111/" in s:
        return "wiley"
    if "pubs.acs.org" in s or "10.1021/" in s:
        return "acs"
    if "pubs.rsc.org" in s or "rsc.org" in s or "10.1039/" in s:
        return "rsc"
    if "nature.com" in s or "10.1038/" in s:
        return "nature"
    if "link.springer.com" in s or "springer.com" in s or "10.1007/" in s:
        return "springer"
    if "cell.com" in s:
        return "cell"
    if "sciencedirect.com" in s or "elsevier.com" in s or "ars.els-cdn.com" in s or "10.1016/" in s:
        return "elsevier"
    if "science.org" in s or "sciencemag.org" in s or "10.1126/" in s:
        return "science"
    if "arxiv.org" in s or "10.48550/" in s:
        return "arxiv"
    if "mdpi.com" in s or "10.3390/" in s:
        return "mdpi"
    if "ieeexplore.ieee.org" in s or "10.1109/" in s:
        return "ieee"
    return "unknown"


def detect_binary_kind(data: bytes, ext_hint: Optional[str] = None, content_type: str = "") -> Optional[str]:
    if not data or len(data) < MIN_VALID_BINARY_BYTES:
        return None

    # PDF magic bytes: %PDF- (allow leading whitespace/BOM if any within first 32 bytes)
    head32 = data[:32]
    if b"%PDF-" in head32:
        return "pdf"

    # OOXML / ZIP magic bytes: PK\x03\x04
    if data[:4] == b"PK\x03\x04":
        # Verify it's not an unrelated zip if ext_hint says doc/docx or content-type says word
        if ext_hint in ("docx", "doc"):
            return "docx"
        if "wordprocessingml" in (content_type or "").lower():
            return "docx"
        # Peek inside first 2KB for [Content_Types].xml or word/
        if b"word/" in data[:4096] or b"[Content_Types].xml" in data[:4096]:
            return "docx"
        return "docx" if ext_hint == "docx" else None

    # Legacy MS Word OLE2 magic bytes
    if data[:4] == b"\xd0\xcf\x11\xe0":
        return "doc"

    # Reject HTML / XML / JSON masquerading as binary
    text_head = data[:256].lstrip().lower()
    if (
        text_head.startswith(b"<!doc")
        or text_head.startswith(b"<html")
        or text_head.startswith(b"<?xml")
        or text_head.startswith(b"{")
        or text_head.startswith(b"<script")
    ):
        return None

    ct = (content_type or "").lower()
    if "application/pdf" in ct:
        return "pdf"
    if "wordprocessingml" in ct:
        return "docx"
    if "application/msword" in ct:
        return "doc"

    return None


def infer_ext_from_url(url: str, label: str = "", content_disposition: str = "") -> Optional[str]:
    combined = f"{url} {content_disposition}".strip().lower()
    if re.search(r"\.pdf(?:[?#&\"\'\s]|$)|/article-supplement/\d+/pdf/|[?&]file=[^&\s]+\.pdf(?:[&\s]|$)", combined):
        return "pdf"
    if re.search(r"\.docx(?:[?#&\"\'\s]|$)|/article-supplement/\d+/docx/|[?&]file=[^&\s]+\.docx(?:[&\s]|$)", combined):
        return "docx"
    if re.search(r"\.doc(?:[?#&\"\'\s]|$)|/article-supplement/\d+/doc/|[?&]file=[^&\s]+\.doc(?:[&\s]|$)", combined):
        return "doc"
    if re.search(r"\bpdf\b", label or "", re.IGNORECASE) and not re.search(r"\.(?:docx?|xlsx?|csv|zip|mp4)\b", combined):
        return "pdf"
    return None


def is_excluded_non_si(text: str) -> bool:
    return bool(EXCLUDE_NON_SI_RE.search(text or ""))


def looks_like_html_challenge(html: str, status_code: int = 200) -> bool:
    if status_code in (401, 403, 429, 503):
        return True
    if not html:
        return True
    sample = html[:8000].lower()
    if "<title>just a moment...</title>" in sample:
        return True
    if "cf-browser-verification" in sample or "_cf_chl_opt" in sample:
        return True
    if len(html) < 2500 and any(marker in sample for marker in HTML_CHALLENGE_MARKERS[:7]):
        return True
    return False


def mime_type_for_ext(ext: str) -> str:
    ext = (ext or "pdf").lower().lstrip(".")
    if ext == "pdf":
        return "application/pdf"
    if ext == "docx":
        return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    if ext == "doc":
        return "application/msword"
    return "application/octet-stream"
