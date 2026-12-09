from __future__ import annotations

import re
from typing import Optional
from urllib.parse import urlparse

from app.detector import infer_ext_from_url
from app.extractors.base import (
    CandidateUrl,
    ExtractionResult,
    dedup_urls,
    extract_meta_values,
    parse_soup,
    pick_si_candidates,
    resolve_abs_url,
)

WILEY_SUPPL_LINK_RE = re.compile(
    r"""(?:href\s*=\s*["']?)(\/action\/downloadSupplement\?[^"'\s<>]+|https?:\/\/[^"'\s<>]+\/action\/downloadSupplement\?[^"'\s<>]+|\/doi\/suppl\/[^"'\s<>]+\/suppl_file\/[^"'\s<>]+)""",
    re.I,
)


def extract_wiley_suppl_endpoint(html: str, base_url: str, doi: str = "") -> Optional[str]:
    origin = "https://onlinelibrary.wiley.com"
    try:
        parsed = urlparse(base_url or "")
        if parsed.hostname and parsed.hostname.lower().endswith("onlinelibrary.wiley.com"):
            origin = f"{parsed.scheme}://{parsed.netloc}"
    except Exception:
        pass

    if html:
        m = re.search(r"""data-suppl\s*=\s*["']([^"']+)["']""", html, re.I)
        if m:
            raw = m.group(1).split("?", 1)[0]
            abs_u = resolve_abs_url(raw, origin + "/")
            if abs_u:
                return abs_u

    clean_doi = (doi or "").strip()
    if clean_doi:
        return f"{origin}/doi/suppl/{clean_doi}"

    m_url = re.search(
        r"onlinelibrary\.wiley\.com/doi/(?:(?:abs|full|epdf|pdf|pdfdirect)/)?(10\.[^?#]+)",
        base_url or "",
        re.I,
    )
    if m_url:
        return f"{origin}/doi/suppl/{m_url.group(1)}"
    return None


def extract_wiley(
    *,
    url: str,
    doi: str = "",
    html: str = "",
    allow_word: bool = True,
    exclude_non_si: bool = True,
) -> ExtractionResult:
    soup = parse_soup(html)
    si_raw: list[CandidateUrl] = []
    ft_urls: list[str] = []

    if soup is not None:
        for pdf_meta in extract_meta_values(soup, ["citation_pdf_url"]):
            abs_pdf = resolve_abs_url(pdf_meta, url)
            if abs_pdf:
                ft_urls.append(abs_pdf)

        for sel in ('a[href*="/doi/pdfdirect/"]', 'a[href*="/doi/epdf/"]', 'a[href*="/doi/pdf/"]'):
            for a in soup.select(sel):
                abs_ft = resolve_abs_url(a.get("href") or "", url)
                if abs_ft:
                    if "/doi/epdf/" in abs_ft:
                        abs_ft = abs_ft.replace("/doi/epdf/", "/doi/pdfdirect/")
                    ft_urls.append(abs_ft)

        si_selectors = [
            'a[href*="/action/downloadSupplement"]',
            'a[href*="/suppl_file/"]',
            "section.article-section__supporting a[href]",
            '[id*="-supinfo-"] a[href]',
            "table.support-info__table a[href]",
        ]
        for a in soup.select(", ".join(si_selectors)):
            abs_u = resolve_abs_url(a.get("href") or "", url)
            if not abs_u:
                continue
            label = a.get_text(" ", strip=True)
            ext = infer_ext_from_url(abs_u, label)
            if ext:
                si_raw.append(CandidateUrl(url=abs_u, ext=ext, label=label, source="html"))

    if html and not si_raw:
        for m in WILEY_SUPPL_LINK_RE.finditer(html):
            abs_u = resolve_abs_url(m.group(1), url or "https://onlinelibrary.wiley.com/")
            if not abs_u:
                continue
            ext = infer_ext_from_url(abs_u)
            if ext:
                si_raw.append(CandidateUrl(url=abs_u, ext=ext, label="", source="regex"))

    clean_doi = (doi or "").strip()
    if not clean_doi:
        m_doi = re.search(r"/doi/(?:(?:abs|full|epdf|pdf|pdfdirect)/)?(10\.[^?#]+)", url or "", re.I)
        if m_doi:
            clean_doi = m_doi.group(1)

    if clean_doi:
        origin = "https://onlinelibrary.wiley.com"
        try:
            p = urlparse(url or "")
            if p.hostname and "wiley.com" in p.hostname.lower():
                origin = f"{p.scheme}://{p.netloc}"
        except Exception:
            pass
        ft_urls.append(f"{origin}/doi/pdfdirect/{clean_doi}?download=true")
        ft_urls.append(f"{origin}/doi/pdf/{clean_doi}")

    return ExtractionResult(
        full_text_urls=dedup_urls(ft_urls),
        si_candidates=pick_si_candidates(si_raw, allow_word=allow_word, exclude_non_si=exclude_non_si),
    )
