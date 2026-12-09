from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.cache import FileCache
from app.config import Settings
from app.http_client import HttpResponse
from app.schemas import FetchRequest
from app.service import PaperFetchService

FAKE_PDF = b"%PDF-1.7\n" + b"A" * 1024
FAKE_DOCX = b"PK\x03\x04word/document.xml" + b"B" * 1024


class FakeHttpClient:
    def __init__(self, routes: dict[str, HttpResponse]) -> None:
        self.routes = routes
        self.calls: list[str] = []

    async def get(self, url: str, **kwargs) -> HttpResponse:
        self.calls.append(url)
        if url in self.routes:
            return self.routes[url]
        return HttpResponse(url=url, status_code=404, headers={"content-type": "text/html"}, content=b"Not Found")

    async def close(self) -> None:
        pass


@pytest.mark.asyncio
async def test_service_uses_candidate_si_urls_and_caches(tmp_path: Path):
    settings = Settings(data_dir=tmp_path, response_mode="url")
    cache = FileCache(settings.resolved_cache_dir)
    si_url = "https://onlinelibrary.wiley.com/action/downloadSupplement?doi=10.1002%2Fadfm.79063&file=si.docx"
    ft_url = "https://onlinelibrary.wiley.com/doi/pdfdirect/10.1002/adfm.79063?download=true"
    landing_url = "https://onlinelibrary.wiley.com/doi/abs/10.1002/adfm.79063"

    http = FakeHttpClient(
        {
            si_url: HttpResponse(
                url=si_url,
                status_code=200,
                headers={"content-type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"},
                content=FAKE_DOCX,
            ),
            landing_url: HttpResponse(
                url=landing_url,
                status_code=200,
                headers={"content-type": "text/html"},
                content=b"<html><head><meta name='citation_pdf_url' content='https://onlinelibrary.wiley.com/doi/pdfdirect/10.1002/adfm.79063?download=true'/></head><body>ok</body></html>",
            ),
            ft_url: HttpResponse(
                url=ft_url,
                status_code=200,
                headers={"content-type": "application/pdf"},
                content=FAKE_PDF,
            ),
        }
    )

    svc = PaperFetchService(settings=settings, cache=cache, http_client=http)  # type: ignore[arg-type]
    req = FetchRequest(
        doi="10.1002/adfm.79063",
        url=landing_url,
        publisher="wiley",
        needFullText=True,
        needSi=True,
        candidateSiUrls=[si_url],
    )

    res1 = await svc.fetch(req)
    assert res1.ok is True
    assert res1.cached is False
    assert res1.fullText is not None
    assert res1.fullText.url and res1.fullText.url.startswith("/files/")
    assert len(res1.si) == 1
    assert res1.si[0].ext == "docx"

    calls_before = len(http.calls)
    res2 = await svc.fetch(req)
    assert res2.ok is True
    assert res2.cached is True
    assert len(http.calls) == calls_before


@pytest.mark.asyncio
async def test_service_wiley_suppl_subpage_and_unpaywall_fallback(tmp_path: Path):
    settings = Settings(
        data_dir=tmp_path,
        unpaywall_email="researcher@example.edu",
        response_mode="base64",
    )
    cache = FileCache(settings.resolved_cache_dir)

    landing = "https://onlinelibrary.wiley.com/doi/abs/10.1002/anie.202400001"
    suppl_ep = "https://onlinelibrary.wiley.com/action/showSupplements"
    si_pdf = "https://onlinelibrary.wiley.com/action/downloadSupplement?doi=10.1002%2Fanie.202400001&file=si.pdf"
    unpaywall_api = "https://api.unpaywall.org/v2/10.1002%2Fanie.202400001?email=researcher%40example.edu"
    oa_pdf = "https://repository.example.edu/papers/anie202400001.pdf"

    http = FakeHttpClient(
        {
            landing: HttpResponse(
                url=landing,
                status_code=200,
                headers={"content-type": "text/html"},
                content=b'<html><body><div data-suppl="/action/showSupplements?doi=10.1002%2Fanie.202400001"></div></body></html>',
            ),
            suppl_ep: HttpResponse(
                url=suppl_ep,
                status_code=200,
                headers={"content-type": "text/html"},
                content=b'<a href="/action/downloadSupplement?doi=10.1002%2Fanie.202400001&file=si.pdf">SI PDF</a>',
            ),
            si_pdf: HttpResponse(
                url=si_pdf,
                status_code=200,
                headers={"content-type": "application/pdf"},
                content=FAKE_PDF,
            ),
            unpaywall_api: HttpResponse(
                url=unpaywall_api,
                status_code=200,
                headers={"content-type": "application/json"},
                content=json.dumps({"best_oa_location": {"url_for_pdf": oa_pdf}}).encode("utf-8"),
            ),
            oa_pdf: HttpResponse(
                url=oa_pdf,
                status_code=200,
                headers={"content-type": "application/pdf"},
                content=FAKE_PDF,
            ),
        }
    )

    svc = PaperFetchService(settings=settings, cache=cache, http_client=http)  # type: ignore[arg-type]
    req = FetchRequest(
        doi="10.1002/anie.202400001",
        url=landing,
        publisher="wiley",
        needFullText=True,
        needSi=True,
    )
    res = await svc.fetch(req)
    assert res.ok is True
    assert res.fullText is not None and res.fullText.base64 is not None
    assert len(res.si) == 1 and res.si[0].base64 is not None


@pytest.mark.asyncio
async def test_service_partial_cache_and_arxiv_fulltext(tmp_path: Path):
    settings = Settings(data_dir=tmp_path, response_mode="url")
    cache = FileCache(settings.resolved_cache_dir)

    landing = "https://arxiv.org/abs/2401.12345"
    pdf_url = "https://arxiv.org/pdf/2401.12345.pdf"

    http = FakeHttpClient(
        {
            landing: HttpResponse(
                url=landing,
                status_code=200,
                headers={"content-type": "text/html"},
                content=b"<html><body><h1>arXiv paper</h1></body></html>",
            ),
            pdf_url: HttpResponse(
                url=pdf_url,
                status_code=200,
                headers={"content-type": "application/pdf"},
                content=FAKE_PDF,
            ),
        }
    )

    svc = PaperFetchService(settings=settings, cache=cache, http_client=http)  # type: ignore[arg-type]
    req = FetchRequest(
        doi="10.48550/arXiv.2401.12345",
        url=landing,
        needFullText=True,
        needSi=False,
    )
    res = await svc.fetch(req)
    assert res.ok is True
    assert res.publisher == "arxiv"
    assert res.fullText is not None
    assert res.si == []
