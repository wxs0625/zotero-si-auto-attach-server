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


def extract_acs(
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

        for sel in ('a[href*="/doi/pdf/"]', 'a[href*="/doi/epdf/"]', 'a.pdf-link[href]'):
            for a in soup.select(sel):
                abs_ft = resolve_abs_url(a.get("href") or "", url)
                if abs_ft:
                    if "/doi/epdf/" in abs_ft:
                        abs_ft = abs_ft.replace("/doi/epdf/", "/doi/pdf/")
                    ft_urls.append(abs_ft)

        si_selectors = [
            'a[href*="/doi/suppl/"]',
            'a[href*="/suppl_file/"]',
            ".supInfoBox a[href]",
            "#supInfoBox a[href]",
            ".dataSuppLink a[href]",
            'a[href*="/article-supplement/"]',
        ]
        for a in soup.select(", ".join(si_selectors)):
            abs_u = resolve_abs_url(a.get("href") or "", url)
            if not abs_u:
                continue
            parent_text = a.parent.get_text(" ", strip=True)[:180] if a.parent else ""
            label = f"{a.get_text(' ', strip=True)} {parent_text}".strip()
            ext = infer_ext_from_url(abs_u, label)
            if ext:
                si_raw.append(CandidateUrl(url=abs_u, ext=ext, label=label, source="html"))

    if html and not si_raw:
        for m in re.finditer(
            r"""(?:href\s*=\s*["']?)((?:https?://[^"'\s<>]+)?/doi/suppl/[^"'\s<>]+\.(?:pdf|docx?)(?:[?#][^"'\s<>]*)?)""",
            html,
            re.I,
        ):
            abs_u = resolve_abs_url(m.group(1), url or "https://pubs.acs.org/")
            if abs_u:
                ext = infer_ext_from_url(abs_u) or "pdf"
                si_raw.append(CandidateUrl(url=abs_u, ext=ext, label="", source="regex"))

    clean_doi = (doi or "").strip()
    if not clean_doi:
        m_doi = re.search(r"/doi/(?:(?:abs|abstract|full|pdf|epdf)/)?(10\.1021/[^?#]+)", url or "", re.I)
        if m_doi:
            clean_doi = m_doi.group(1)
    if clean_doi:
        ft_urls.append(f"https://pubs.acs.org/doi/pdf/{clean_doi}?download=true")

    return ExtractionResult(
        full_text_urls=dedup_urls(ft_urls),
        si_candidates=pick_si_candidates(si_raw, allow_word=allow_word, exclude_non_si=exclude_non_si),
    )
