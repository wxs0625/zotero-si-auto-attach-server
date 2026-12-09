from __future__ import annotations

import re
from typing import Optional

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


def build_nature_cdn_url(doi: str = "", url: str = "") -> Optional[str]:
    src = f"{doi or ''} {url or ''}"
    m = re.search(r"s(\d{5})-(\d{3})-(\d{4,6})-([a-z0-9])", src, re.I)
    if not m:
        return None
    journal = m.group(1)
    yr3 = m.group(2)
    year = f"20{yr3[1:]}" if yr3.startswith("0") else f"2{yr3}"
    num = str(int(m.group(3)))
    full_id = f"s{journal}-{yr3}-{m.group(3)}-{m.group(4).lower()}"
    return (
        f"https://static-content.springer.com/esm/art%3A10.1038%2F{full_id}/"
        f"MediaObjects/{journal}_{year}_{num}_MOESM1_ESM.pdf"
    )


def extract_nature_springer(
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

        for sel in ('a[data-test="download-pdf"][href]', 'a[href$=".pdf"][data-track-action*="pdf"]'):
            for a in soup.select(sel):
                abs_ft = resolve_abs_url(a.get("href") or "", url)
                if abs_ft:
                    ft_urls.append(abs_ft)

        si_selectors = [
            'a[data-test="supp-info-link"][href]',
            "section#supplementary-information a[href]",
            "#Sec-Supplementary a[href]",
            'a[href*="MOESM"][href]',
        ]
        for a in soup.select(", ".join(si_selectors)):
            abs_u = resolve_abs_url(a.get("href") or "", url)
            if not abs_u:
                continue
            container = a.find_parent(class_="c-article-supplementary__item") or a.parent
            ctx = container.get_text(" ", strip=True)[:180] if container else ""
            track = a.get("data-track-label") or ""
            label = f"{a.get_text(' ', strip=True)} {track} {ctx}".strip()
            ext = infer_ext_from_url(abs_u, label)
            if ext:
                si_raw.append(CandidateUrl(url=abs_u, ext=ext, label=label, source="html"))

    if html and not si_raw:
        for m in re.finditer(
            r"""(?:href\s*=\s*["']?)(https?://static-content\.springer\.com/esm/[^"'\s<>]+MOESM[^"'\s<>]+)""",
            html,
            re.I,
        ):
            abs_u = resolve_abs_url(m.group(1), url)
            if abs_u:
                ctx = re.sub(r"<[^>]+>", " ", html[max(0, m.start() - 80):min(len(html), m.end() + 220)]).strip()
                ext = infer_ext_from_url(abs_u, ctx) or "pdf"
                si_raw.append(CandidateUrl(url=abs_u, ext=ext, label=ctx, source="regex"))

    # Synthesize direct Nature CDN SI & PDF URLs
    nat_cdn = build_nature_cdn_url(doi=doi, url=url)
    if nat_cdn:
        si_raw.append(CandidateUrl(url=nat_cdn, ext="pdf", label="Supplementary Information CDN", source="cdn"))

    m_nat_id = re.search(r"(?:nature\.com/articles/|10\.1038/)([a-z0-9-]+)", f"{url} {doi}", re.I)
    if m_nat_id and ("nature.com" in (url or "").lower() or (doi or "").lower().startswith("10.1038/")):
        ft_urls.append(f"https://www.nature.com/articles/{m_nat_id.group(1)}.pdf")

    if "springer.com" in (url or "").lower() or (doi or "").lower().startswith("10.1007/"):
        clean_doi = (doi or "").strip()
        if not clean_doi:
            m_sp = re.search(r"/article/(10\.1007/[^?#]+)", url or "", re.I)
            if m_sp:
                clean_doi = m_sp.group(1)
        if clean_doi:
            ft_urls.append(f"https://link.springer.com/content/pdf/{clean_doi}.pdf")

    picked_si = pick_si_candidates(si_raw, allow_word=allow_word, exclude_non_si=exclude_non_si)
    if exclude_non_si and len(picked_si) > 1:
        preferred = [
            c
            for c in picked_si
            if re.search(
                r"supplementary\s+information|supporting\s+information|electronic\s+supplementary",
                c.label,
                re.I,
            )
        ]
        if preferred:
            rest = [c for c in picked_si if c not in preferred]
            picked_si = preferred + rest

    return ExtractionResult(
        full_text_urls=dedup_urls(ft_urls),
        si_candidates=picked_si,
    )
