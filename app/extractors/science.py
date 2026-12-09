from __future__ import annotations

import re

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


def extract_science(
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

        for sel in ('a[href*="/doi/pdf/"]', 'a[href*="/doi/epdf/"]'):
            for a in soup.select(sel):
                abs_ft = resolve_abs_url(a.get("href") or "", url)
                if abs_ft:
                    ft_urls.append(abs_ft.replace("/doi/epdf/", "/doi/pdf/"))

        si_selectors = [
            "section#supplementary-materials a[href]",
            ".supplementary-materials a[href]",
            'a[href*="/doi/suppl/"]',
            'a[href*="/action/downloadSupplement"]',
        ]
        for a in soup.select(", ".join(si_selectors)):
            abs_u = resolve_abs_url(a.get("href") or "", url)
            if not abs_u:
                continue
            label = a.get_text(" ", strip=True)
            ext = infer_ext_from_url(abs_u, label)
            if ext:
                si_raw.append(CandidateUrl(url=abs_u, ext=ext, label=label, source="html"))

    clean_doi = (doi or "").strip()
    if not clean_doi:
        m_doi = re.search(r"/doi/(?:(?:abs|full|pdf|epdf)/)?(10\.1126/[^?#]+)", url or "", re.I)
        if m_doi:
            clean_doi = m_doi.group(1)
    if clean_doi:
        ft_urls.append(f"https://www.science.org/doi/pdf/{clean_doi}?download=true")

    return ExtractionResult(
        full_text_urls=dedup_urls(ft_urls),
        si_candidates=pick_si_candidates(si_raw, allow_word=allow_word, exclude_non_si=exclude_non_si),
    )
