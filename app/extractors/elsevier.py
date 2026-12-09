from __future__ import annotations

import re
from typing import Optional

from bs4 import BeautifulSoup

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

PII_URL_RE = re.compile(r"(?:/pii/|/(?:abstract|fulltext)/)([SB][0-9A-Z()-]{15,24})", re.I)
PII_HTML_RE = re.compile(r"1-s2\.0-([SB][0-9A-Z]{16})-mmc\d+\.(?:pdf|docx?)", re.I)
EID_MMC_RE = re.compile(r"1-s2\.0-[A-Z0-9]+-mmc\d+\.(?:pdf|docx?)", re.I)


def extract_pii(url: str = "", html: str = "", soup: Optional[BeautifulSoup] = None) -> Optional[str]:
    for source in (url,):
        m = PII_URL_RE.search(source or "")
        if m:
            norm = re.sub(r"[^0-9A-Z]", "", m.group(1)).upper()
            if len(norm) >= 16:
                return norm

    if soup is not None:
        for meta_val in extract_meta_values(soup, ["citation_pii", "els-pii", "dc.identifier"]):
            norm = re.sub(r"[^0-9A-Z]", "", meta_val).upper()
            if re.match(r"^[SB][0-9A-Z]{15,24}$", norm):
                return norm

    if html and not si_raw:
        m = PII_HTML_RE.search(html)
        if m:
            return m.group(1).upper()
        m2 = re.search(r'"pii"\s*:\s*"([SB][0-9A-Z]{15,24})"', html, re.I)
        if m2:
            return m2.group(1).upper()
    return None


def synthesize_elsevier_cdn_urls(pii: str, allow_word: bool = True) -> list[CandidateUrl]:
    if not pii:
        return []
    exts = ["pdf", "docx", "doc"] if allow_word else ["pdf"]
    out: list[CandidateUrl] = []
    for idx in (1, 2):
        for ext in exts:
            out.append(
                CandidateUrl(
                    url=f"https://ars.els-cdn.com/content/image/1-s2.0-{pii}-mmc{idx}.{ext}",
                    ext=ext,
                    label=f"Elsevier CDN mmc{idx}.{ext}",
                    source="cdn",
                )
            )
    return out


def extract_elsevier(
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

        for sel in (
            'a[href*="/pdfft"]',
            'a[href*="/pdf/"][href*=".pdf"]',
            'a[href*="/action/showPdf"]',
            'a.pdf-download[href]',
        ):
            for a in soup.select(sel):
                abs_ft = resolve_abs_url(a.get("href") or "", url)
                if abs_ft:
                    ft_urls.append(abs_ft)

        selectors = [
            ".e-component a.download-link[href]",
            'a[href*="ars.els-cdn.com"][href*="mmc"]',
            'a[href*="-mmc"]',
            'a[href*="/cms/10.1016/"]',
            ".supplemental-information a[href]",
        ]
        for a in soup.select(", ".join(selectors)):
            href = a.get("href") or ""
            abs_u = resolve_abs_url(href, url)
            if not abs_u:
                continue
            parent_text = a.parent.get_text(" ", strip=True)[:220] if a.parent else ""
            label = f"{a.get_text(' ', strip=True)} {parent_text}".strip()
            ext = infer_ext_from_url(abs_u, label)
            if ext:
                si_raw.append(CandidateUrl(url=abs_u, ext=ext, label=label, source="html"))

    if html:
        for m in EID_MMC_RE.finditer(html):
            fname = m.group(0)
            abs_u = f"https://ars.els-cdn.com/content/image/{fname}"
            start = max(0, m.start() - 80)
            end = min(len(html), m.end() + 220)
            ctx = re.sub(r"<[^>]+>", " ", html[start:end])
            ext = infer_ext_from_url(abs_u, ctx) or "pdf"
            si_raw.append(CandidateUrl(url=abs_u, ext=ext, label=ctx.strip(), source="regex"))

    pii = extract_pii(url=url, html=html, soup=soup)
    if pii:
        if "cell.com" in (url or "").lower():
            ft_urls.append(f"https://www.cell.com/action/showPdf?pii={pii}")
        ft_urls.append(f"https://www.sciencedirect.com/science/article/pii/{pii}/pdfft?isDTMRedir=true&download=true")
        si_raw.extend(synthesize_elsevier_cdn_urls(pii, allow_word=allow_word))

    picked_si = pick_si_candidates(si_raw, allow_word=allow_word, exclude_non_si=exclude_non_si)
    # Prefer Document S1 / mmc1 when exclude_non_si is enabled
    if exclude_non_si and len(picked_si) > 1:
        preferred = [
            c
            for c in picked_si
            if re.search(
                r"document\s*s1|supplemental\s+information|supporting\s+information|supplementary|mmc1\.",
                f"{c.label} {c.url}",
                re.I,
            )
        ]
        if preferred:
            # Keep preferred first, followed by remaining
            rest = [c for c in picked_si if c not in preferred]
            picked_si = preferred + rest

    return ExtractionResult(
        full_text_urls=dedup_urls(ft_urls),
        si_candidates=picked_si,
    )
