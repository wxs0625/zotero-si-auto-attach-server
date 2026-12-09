from __future__ import annotations

import asyncio
import base64
import json
import logging
from typing import Optional
from urllib.parse import quote

from app.cache import CachedArtifact, FileCache, PaperCacheRecord, make_paper_key
from app.config import Settings
from app.detector import (
    detect_binary_kind,
    detect_publisher,
    infer_ext_from_url,
    is_excluded_non_si,
    looks_like_html_challenge,
    normalize_doi,
)
from app.extractors import CandidateUrl, run_extractors
from app.extractors.base import dedup_urls
from app.extractors.elsevier import extract_pii
from app.extractors.wiley import extract_wiley_suppl_endpoint
from app.http_client import HttpClient
from app.schemas import AttachmentEntry, FetchRequest, FetchResponse

logger = logging.getLogger(__name__)


class PaperFetchService:
    def __init__(
        self,
        settings: Settings,
        cache: FileCache,
        http_client: HttpClient,
    ) -> None:
        self.settings = settings
        self.cache = cache
        self.http_client = http_client
        self._locks: dict[str, asyncio.Lock] = {}

    def _get_lock(self, key: str) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    def _artifact_to_entry(
        self,
        artifact: CachedArtifact,
        mode: str,
    ) -> AttachmentEntry:
        if mode == "base64":
            raw = self.cache.read_file_bytes(artifact.filename)
            if raw is not None:
                return AttachmentEntry(
                    url=None,
                    base64=base64.b64encode(raw).decode("ascii"),
                    ext=artifact.ext,
                    title=artifact.title,
                )
        return AttachmentEntry(
            url=f"/files/{artifact.filename}",
            base64=None,
            ext=artifact.ext,
            title=artifact.title,
        )

    async def _download_binary(
        self,
        url: str,
        *,
        referer: str = "",
        expected_ext: Optional[str] = None,
        extra_headers: Optional[dict[str, str]] = None,
        use_ezproxy: bool = True,
    ) -> Optional[tuple[bytes, str]]:
        try:
            resp = await self.http_client.get(
                url,
                referer=referer,
                accept="application/pdf,application/octet-stream,*/*;q=0.8",
                extra_headers=extra_headers,
                use_ezproxy=use_ezproxy,
            )
        except Exception as exc:
            logger.debug("Binary download error for %s: %s", url, exc)
            return None

        if resp.status_code < 200 or resp.status_code >= 400:
            logger.debug("Binary download HTTP %s for %s", resp.status_code, url)
            return None

        kind = detect_binary_kind(
            resp.content,
            ext_hint=expected_ext,
            content_type=resp.header("content-type"),
        )
        if not kind:
            logger.debug("Invalid binary payload (not PDF/DOCX/DOC) from %s", url)
            return None
        return resp.content, kind

    async def _fetch_unpaywall_pdfs(self, doi: str) -> list[str]:
        email = (self.settings.unpaywall_email or "").strip()
        if not doi or not email:
            return []
        api_url = f"https://api.unpaywall.org/v2/{quote(doi, safe='')}?email={quote(email, safe='')}"
        try:
            resp = await self.http_client.get(
                api_url,
                accept="application/json",
                use_ezproxy=False,
                prefer_curl=False,
            )
            if resp.status_code != 200:
                return []
            data = json.loads(resp.text)
            urls: list[str] = []
            best = data.get("best_oa_location") or {}
            if best.get("url_for_pdf"):
                urls.append(str(best["url_for_pdf"]))
            for loc in data.get("oa_locations") or []:
                if isinstance(loc, dict) and loc.get("url_for_pdf"):
                    urls.append(str(loc["url_for_pdf"]))
            return dedup_urls(urls)
        except Exception as exc:
            logger.debug("Unpaywall lookup failed for %s: %s", doi, exc)
            return []

    async def _fetch_crossref_pdfs(self, doi: str) -> list[str]:
        if not doi:
            return []
        api_url = f"https://api.crossref.org/works/{quote(doi, safe='')}"
        try:
            resp = await self.http_client.get(
                api_url,
                accept="application/json",
                use_ezproxy=False,
                prefer_curl=False,
            )
            if resp.status_code != 200:
                return []
            data = json.loads(resp.text)
            links = (data.get("message") or {}).get("link") or []
            urls: list[str] = []
            for link in links:
                if not isinstance(link, dict):
                    continue
                ct = str(link.get("content-type") or "").lower()
                u = str(link.get("URL") or "").strip()
                if u and ("pdf" in ct or u.lower().endswith(".pdf")):
                    urls.append(u)
            return dedup_urls(urls)
        except Exception as exc:
            logger.debug("Crossref lookup failed for %s: %s", doi, exc)
            return []

    async def fetch(self, req: FetchRequest) -> FetchResponse:
        clean_doi = normalize_doi(req.doi)
        paper_key = make_paper_key(doi=clean_doi, url=req.url, title=req.title)
        mode = req.responseMode or self.settings.response_mode

        async with self._get_lock(paper_key):
            return await self._fetch_locked(req, clean_doi, paper_key, mode)

    async def _fetch_locked(
        self,
        req: FetchRequest,
        clean_doi: str,
        paper_key: str,
        mode: str,
    ) -> FetchResponse:
        record = self.cache.load_paper(paper_key)
        need_ft = bool(req.needFullText)
        need_si = bool(req.needSi)

        if record is not None:
            ft_satisfied = (not need_ft) or (record.full_text is not None)
            si_satisfied = (not need_si) or bool(record.si_list)
            if ft_satisfied and si_satisfied:
                return FetchResponse(
                    ok=True,
                    fullText=self._artifact_to_entry(record.full_text, mode) if (need_ft and record.full_text) else None,
                    si=[self._artifact_to_entry(a, mode) for a in record.si_list] if need_si else [],
                    publisher=record.publisher,
                    cached=True,
                    message="Served from cache",
                )

        if record is None:
            record = PaperCacheRecord(paper_key=paper_key)

        raw_url = (req.url or "").strip()
        start_url = raw_url
        if not start_url or not start_url.startswith(("http://", "https://")):
            start_url = f"https://doi.org/{quote(clean_doi, safe='/')}" if clean_doi else ""
        elif start_url.lower().endswith(".pdf") and clean_doi:
            # If the client URL itself is a PDF link, resolve landing page via DOI for SI discovery
            start_url = f"https://doi.org/{quote(clean_doi, safe='/')}"

        publisher = detect_publisher(start_url or raw_url, clean_doi, req.publisher)
        debug_info: dict = {
            "paperKey": paper_key,
            "startUrl": start_url,
            "triedFullTextUrls": [],
            "triedSiUrls": [],
        }

        still_need_ft = need_ft and record.full_text is None
        still_need_si = need_si and not record.si_list

        # 1. Try client-provided candidateSiUrls first if SI is needed
        if still_need_si and req.candidateSiUrls:
            si_idx = 0
            for cand_url in req.candidateSiUrls:
                if not cand_url or not cand_url.startswith(("http://", "https://")):
                    continue
                if self.settings.exclude_non_si and is_excluded_non_si(cand_url):
                    continue
                ext_hint = infer_ext_from_url(cand_url)
                if ext_hint in ("docx", "doc") and not self.settings.allow_word_si:
                    continue
                debug_info["triedSiUrls"].append(cand_url)
                dl = await self._download_binary(
                    cand_url,
                    referer=start_url or raw_url,
                    expected_ext=ext_hint,
                )
                if dl:
                    data, kind = dl
                    if kind in ("docx", "doc") and not self.settings.allow_word_si:
                        continue
                    si_idx += 1
                    title = "Supporting Information PDF" if si_idx == 1 else f"Supporting Information PDF ({si_idx})"
                    art = self.cache.store_bytes(
                        paper_key=paper_key,
                        kind="si",
                        index=si_idx,
                        ext=kind,
                        data=data,
                        title=title,
                        source_url=cand_url,
                    )
                    record.si_list.append(art)
                    if si_idx >= self.settings.max_si_files or (
                        self.settings.exclude_non_si and publisher in ("elsevier", "cell", "nature", "springer")
                    ):
                        break
            still_need_si = not record.si_list

        # 2. Fetch article landing page HTML when anything is still missing
        effective_url = start_url or raw_url
        html = ""
        if (still_need_ft or still_need_si) and start_url:
            try:
                page_resp = await self.http_client.get(start_url)
                effective_url = page_resp.url or start_url
                publisher = detect_publisher(effective_url, clean_doi, publisher)

                # If landing URL directly returned a PDF binary
                direct_kind = detect_binary_kind(
                    page_resp.content,
                    content_type=page_resp.header("content-type"),
                )
                if direct_kind == "pdf":
                    if still_need_ft:
                        record.full_text = self.cache.store_bytes(
                            paper_key=paper_key,
                            kind="main",
                            index=1,
                            ext="pdf",
                            data=page_resp.content,
                            title="Full Text PDF",
                            source_url=effective_url,
                        )
                        still_need_ft = False
                elif page_resp.status_code < 400 or not looks_like_html_challenge(page_resp.text, page_resp.status_code):
                    html = page_resp.text
                else:
                    debug_info["landingBlockedStatus"] = page_resp.status_code
            except Exception as exc:
                logger.debug("Landing page fetch failed for %s: %s", start_url, exc)
                debug_info["landingError"] = str(exc)

        # 3. Run publisher extractors (works both with HTML and via deterministic URL/CDN synthesis)
        ft_candidates: list[str] = []
        si_candidates: list[CandidateUrl] = []

        if still_need_ft or still_need_si:
            extracted = run_extractors(
                publisher,
                url=effective_url,
                doi=clean_doi,
                html=html,
                allow_word=self.settings.allow_word_si,
                exclude_non_si=self.settings.exclude_non_si,
            )
            ft_candidates.extend(extracted.full_text_urls)
            si_candidates.extend(extracted.si_candidates)

            if raw_url and raw_url.lower().endswith(".pdf"):
                ft_candidates.insert(0, raw_url)

            # Wiley subpage fallback (/doi/suppl/{doi})
            if still_need_si and not si_candidates and publisher == "wiley":
                suppl_ep = extract_wiley_suppl_endpoint(html, effective_url, clean_doi)
                if suppl_ep:
                    try:
                        sub_resp = await self.http_client.get(
                            suppl_ep,
                            referer=effective_url,
                            extra_headers={"X-Requested-With": "XMLHttpRequest"},
                        )
                        if sub_resp.status_code < 400:
                            sub_ext = run_extractors(
                                "wiley",
                                url=effective_url,
                                doi=clean_doi,
                                html=sub_resp.text,
                                allow_word=self.settings.allow_word_si,
                                exclude_non_si=self.settings.exclude_non_si,
                            )
                            si_candidates.extend(sub_ext.si_candidates)
                    except Exception as exc:
                        logger.debug("Wiley suppl endpoint failed (%s): %s", suppl_ep, exc)

            # ACS subpage fallback (/doi/suppl/{doi})
            if still_need_si and not si_candidates and publisher == "acs" and clean_doi:
                acs_suppl = f"https://pubs.acs.org/doi/suppl/{clean_doi}"
                try:
                    sub_resp = await self.http_client.get(acs_suppl, referer=effective_url)
                    if sub_resp.status_code < 400:
                        sub_ext = run_extractors(
                            "acs",
                            url=acs_suppl,
                            doi=clean_doi,
                            html=sub_resp.text,
                            allow_word=self.settings.allow_word_si,
                            exclude_non_si=self.settings.exclude_non_si,
                        )
                        si_candidates.extend(sub_ext.si_candidates)
                except Exception as exc:
                    logger.debug("ACS suppl endpoint failed (%s): %s", acs_suppl, exc)

        # 4. Download Full Text PDF if still needed
        if still_need_ft:
            # Optional Elsevier TDM API if configured
            if publisher in ("elsevier", "cell") and self.settings.elsevier_api_key:
                pii = extract_pii(url=effective_url, html=html)
                if pii:
                    api_url = f"https://api.elsevier.com/content/article/pii/{pii}?httpAccept=application/pdf"
                    debug_info["triedFullTextUrls"].append(api_url)
                    dl = await self._download_binary(
                        api_url,
                        expected_ext="pdf",
                        extra_headers={"X-ELS-APIKey": self.settings.elsevier_api_key},
                        use_ezproxy=False,
                    )
                    if dl and dl[1] == "pdf":
                        record.full_text = self.cache.store_bytes(
                            paper_key=paper_key,
                            kind="main",
                            index=1,
                            ext="pdf",
                            data=dl[0],
                            title="Full Text PDF",
                            source_url=api_url,
                        )
                        still_need_ft = False

            if still_need_ft:
                for ft_url in dedup_urls(ft_candidates):
                    debug_info["triedFullTextUrls"].append(ft_url)
                    dl = await self._download_binary(ft_url, referer=effective_url, expected_ext="pdf")
                    if dl and dl[1] == "pdf":
                        record.full_text = self.cache.store_bytes(
                            paper_key=paper_key,
                            kind="main",
                            index=1,
                            ext="pdf",
                            data=dl[0],
                            title="Full Text PDF",
                            source_url=ft_url,
                        )
                        still_need_ft = False
                        break

            # Open Access fallbacks (Unpaywall + Crossref) if publisher blocked Full Text
            if still_need_ft and clean_doi:
                oa_urls = await self._fetch_unpaywall_pdfs(clean_doi)
                if not oa_urls:
                    oa_urls = await self._fetch_crossref_pdfs(clean_doi)
                for oa_url in oa_urls:
                    debug_info["triedFullTextUrls"].append(oa_url)
                    dl = await self._download_binary(oa_url, referer=effective_url, expected_ext="pdf", use_ezproxy=False)
                    if dl and dl[1] == "pdf":
                        record.full_text = self.cache.store_bytes(
                            paper_key=paper_key,
                            kind="main",
                            index=1,
                            ext="pdf",
                            data=dl[0],
                            title="Full Text PDF",
                            source_url=oa_url,
                        )
                        still_need_ft = False
                        break

        # 5. Download SI files if still needed
        if still_need_si and si_candidates:
            si_idx = len(record.si_list)
            single_si_only = self.settings.exclude_non_si and publisher in ("elsevier", "cell", "nature", "springer")
            for cand in si_candidates:
                debug_info["triedSiUrls"].append(cand.url)
                dl = await self._download_binary(
                    cand.url,
                    referer=effective_url,
                    expected_ext=cand.ext,
                )
                if not dl:
                    continue
                data, kind = dl
                if kind in ("docx", "doc") and not self.settings.allow_word_si:
                    continue
                si_idx += 1
                title = "Supporting Information PDF" if si_idx == 1 else f"Supporting Information PDF ({si_idx})"
                art = self.cache.store_bytes(
                    paper_key=paper_key,
                    kind="si",
                    index=si_idx,
                    ext=kind,
                    data=data,
                    title=title,
                    source_url=cand.url,
                )
                record.si_list.append(art)
                if single_si_only or cand.source == "cdn" or si_idx >= self.settings.max_si_files:
                    break

        record.publisher = publisher
        if record.full_text or record.si_list:
            self.cache.save_paper(record)

        ft_entry = (
            self._artifact_to_entry(record.full_text, mode)
            if (need_ft and record.full_text is not None)
            else None
        )
        si_entries = (
            [self._artifact_to_entry(a, mode) for a in record.si_list]
            if need_si
            else []
        )
        ok = (ft_entry is not None) or bool(si_entries)
        msg = "Fetched successfully" if ok else "Could not retrieve requested attachments (paywall/challenge or no SI found)"

        return FetchResponse(
            ok=ok,
            fullText=ft_entry,
            si=si_entries,
            publisher=publisher,
            cached=False,
            message=msg,
            debug=debug_info,
        )
