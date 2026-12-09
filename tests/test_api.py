from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.http_client import HttpResponse
from app.main import create_app

FAKE_PDF = b"%PDF-1.7\n" + b"Z" * 1024


class MockHttpClient:
    def __init__(self) -> None:
        self.routes = {
            "https://www.nature.com/articles/s41586-024-07123-4": HttpResponse(
                url="https://www.nature.com/articles/s41586-024-07123-4",
                status_code=200,
                headers={"content-type": "text/html"},
                content=b"""
                <html>
                  <head><meta name="citation_pdf_url" content="https://www.nature.com/articles/s41586-024-07123-4.pdf"/></head>
                  <body>
                    <section id="supplementary-information">
                      <a data-test="supp-info-link" href="https://static-content.springer.com/esm/art%3A10.1038%2Fs41586-024-07123-4/MediaObjects/41586_2024_7123_MOESM1_ESM.pdf">Supplementary Information</a>
                    </section>
                  </body>
                </html>
                """,
            ),
            "https://www.nature.com/articles/s41586-024-07123-4.pdf": HttpResponse(
                url="https://www.nature.com/articles/s41586-024-07123-4.pdf",
                status_code=200,
                headers={"content-type": "application/pdf"},
                content=FAKE_PDF,
            ),
            "https://static-content.springer.com/esm/art%3A10.1038%2Fs41586-024-07123-4/MediaObjects/41586_2024_7123_MOESM1_ESM.pdf": HttpResponse(
                url="https://static-content.springer.com/esm/art%3A10.1038%2Fs41586-024-07123-4/MediaObjects/41586_2024_7123_MOESM1_ESM.pdf",
                status_code=200,
                headers={"content-type": "application/pdf"},
                content=FAKE_PDF,
            ),
        }

    async def get(self, url: str, **kwargs) -> HttpResponse:
        return self.routes.get(
            url,
            HttpResponse(url=url, status_code=404, headers={"content-type": "text/html"}, content=b"Not Found"),
        )

    async def close(self) -> None:
        pass


def test_health_and_auth_and_fetch_flow(tmp_path: Path):
    settings = Settings(data_dir=tmp_path, api_key="secret-token-123", response_mode="url")
    app = create_app(settings=settings, http_client=MockHttpClient())  # type: ignore[arg-type]

    with TestClient(app) as client:
        for path in ("/api/v1/health", "/health", "/ping"):
            r = client.get(path)
            assert r.status_code == 200
            data = r.json()
            assert data["ok"] is True
            assert data["authRequired"] is True
            assert data["authenticated"] is False

        r_authed_health = client.get("/api/v1/health", headers={"Authorization": "Bearer secret-token-123"})
        assert r_authed_health.status_code == 200
        assert r_authed_health.json()["authenticated"] is True

        payload = {
            "doi": "10.1038/s41586-024-07123-4",
            "url": "https://www.nature.com/articles/s41586-024-07123-4",
            "publisher": "nature",
            "needFullText": True,
            "needSi": True,
            "candidateSiUrls": [],
        }

        # Unauthorized fetch rejected
        r_unauth = client.post("/api/v1/fetch", json=payload)
        assert r_unauth.status_code == 401

        # Authorized via X-API-Key
        r_ok = client.post("/api/v1/fetch", json=payload, headers={"X-API-Key": "secret-token-123"})
        assert r_ok.status_code == 200
        body = r_ok.json()
        assert body["ok"] is True
        assert body["publisher"] == "nature"
        assert body["fullText"]["title"] == "Full Text PDF"
        assert body["fullText"]["url"].startswith("/files/")
        assert len(body["si"]) == 1
        assert body["si"][0]["title"] == "Supporting Information PDF"

        # Download cached files with auth
        ft_dl = client.get(body["fullText"]["url"], headers={"Authorization": "Bearer secret-token-123"})
        assert ft_dl.status_code == 200
        assert ft_dl.headers["content-type"] == "application/pdf"
        assert ft_dl.content == FAKE_PDF

        # Path traversal & missing files blocked
        r_missing = client.get("/files/nonexistent.pdf", headers={"X-API-Key": "secret-token-123"})
        assert r_missing.status_code == 404
        r_trav = client.get("/files/..%2F..%2Fetc%2Fpasswd", headers={"X-API-Key": "secret-token-123"})
        assert r_trav.status_code == 404
