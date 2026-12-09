from __future__ import annotations

import re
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

SI_KEYWORDS_RE = re.compile(
    r"supplement(?:al|ary)?|supporting\s+info|additional\s+file|electronic\s+supplementary|\besi\b",
    re.I,
)


def extract_generic(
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

    # arXiv direct PDF synthesis
    arxiv_m = re.search(r"(?:arxiv\.org/(?:abs|pdf)/|10\.48550/arXiv\.)(\d{4}\.\d{4,5}(?:v\d+)?)", f"{url} {doi}", re.I)
    if arxiv_m:
        ft_urls.append(f"https://arxiv.org/pdf/{arxiv_m.group(1)}.pdf")

    # MDPI direct PDF / SI synthesis
    if "mdpi.com" in (url or "").lower():
        clean_u = url.split("?", 1)[0].rstrip("/")
        if not clean_u.endswith("/pdf"):
            ft_urls.append(f"{clean_u}/pdf")

    if soup is not None:
        for pdf_meta in extract_meta_values(soup, ["citation_pdf_url"]):
            abs_pdf = resolve_abs_url(pdf_meta, url)
            if abs_pdf:
                ft_urls.append(abs_pdf)

        for a in soup.find_all("a", href=True):
            href = a.get("href") or ""
            abs_u = resolve_abs_url(href, url)
            if not abs_u:
                continue
            txt = a.get_text(" ", strip=True)
            parent_txt = a.parent.get_text(" ", strip=True)[:160] if a.parent else ""
            ctx = f"{txt} {parent_txt}".strip()
            ext = infer_ext_from_url(abs_u, ctx)

            if ext and SI_KEYWORDS_RE.search(f"{ctx} {abs_u}"):
                si_raw.append(CandidateUrl(url=abs_u, ext=ext, label=ctx, source="html"))
            elif ext == "pdf" and re.search(r"full\s*text|download\s*pdf|\bpdf\b", txt, re.I):
                ft_urls.append(abs_u)

    # Also check MDPI supplementary link pattern (/s1)
    if "mdpi.com" in (url or "").lower() and soup is not None:
        for a in soup.select('a[href*="/s1"], a[href*="supplementary"]'):
            abs_u = resolve_abs_url(a.get("href") or "", url)
            if abs_u:
                si_raw.append(CandidateUrl(url=abs_u, ext="pdf", label=a.get_text(" ", strip=True), source="html"))

    return ExtractionResult(
        full_text_urls=dedup_urls(ft_urls),
        si_candidates=pick_si_candidates(si_raw, allow_word=allow_word, exclude_non_si=exclude_non_si),
    )
