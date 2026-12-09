from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.http_client import HttpResponse
from app.main import create_app

FAKE_PDF = b"%PDF-1.7\n" + b"X" * 1024


class MockPaperHttpClient:
    def __init__(self) -> None:
        self.routes = {
            "https://arxiv.org/abs/2401.00001": HttpResponse(
                url="https://arxiv.org/abs/2401.00001", status_code=200, headers={"content-type": "text/html"}, content=b"<html>1</html>"
            ),
            "https://arxiv.org/pdf/2401.00001.pdf": HttpResponse(
                url="https://arxiv.org/pdf/2401.00001.pdf", status_code=200, headers={"content-type": "application/pdf"}, content=FAKE_PDF
            ),
            "https://arxiv.org/abs/2401.00002": HttpResponse(
                url="https://arxiv.org/abs/2401.00002", status_code=200, headers={"content-type": "text/html"}, content=b"<html>2</html>"
            ),
            "https://arxiv.org/pdf/2401.00002.pdf": HttpResponse(
                url="https://arxiv.org/pdf/2401.00002.pdf", status_code=200, headers={"content-type": "application/pdf"}, content=FAKE_PDF
            ),
            "https://arxiv.org/abs/2401.00003": HttpResponse(
                url="https://arxiv.org/abs/2401.00003", status_code=200, headers={"content-type": "text/html"}, content=b"<html>3</html>"
            ),
            "https://arxiv.org/pdf/2401.00003.pdf": HttpResponse(
                url="https://arxiv.org/pdf/2401.00003.pdf", status_code=200, headers={"content-type": "application/pdf"}, content=FAKE_PDF
            ),
        }

    async def get(self, url: str, **kwargs) -> HttpResponse:
        return self.routes.get(
            url,
            HttpResponse(url=url, status_code=404, headers={"content-type": "text/html"}, content=b"Not Found"),
        )

    async def close(self) -> None:
        pass


def test_admin_login_batch_keys_quota_and_no_proxy_ui(tmp_path: Path):
    settings = Settings(data_dir=tmp_path, api_key="", response_mode="url")
    app = create_app(settings=settings, http_client=MockPaperHttpClient())  # type: ignore[arg-type]

    with TestClient(app) as client:
        # 1. Verify UI has no proxy fields
        r_ui = client.get("/")
        assert r_ui.status_code == 200
        assert "SI Auto-Attach 服务端管理后台" in r_ui.text
        assert "UPSTREAM_PROXY" not in r_ui.text
        assert "EZPROXY_PREFIX" not in r_ui.text

        # 2. Before setup, admin endpoints reject
        assert client.get("/api/v1/admin/keys").status_code == 401
        st0 = client.get("/api/v1/admin/status").json()
        assert st0["adminConfigured"] is False
        assert st0["loggedIn"] is False

        # 3. Initial admin setup
        r_setup = client.post("/api/v1/admin/setup", json={"username": "boss", "password": "pw1234"})
        assert r_setup.status_code == 200
        token = r_setup.json()["sessionToken"]
        assert r_setup.json()["username"] == "boss"

        # Repeat setup blocked
        assert client.post("/api/v1/admin/setup", json={"username": "other", "password": "pw1234"}).status_code == 409

        # Wrong login rejected, valid login works
        assert client.post("/api/v1/admin/login", json={"username": "boss", "password": "wrong"}).status_code == 401
        r_login = client.post("/api/v1/admin/login", json={"username": "boss", "password": "pw1234"})
        assert r_login.status_code == 200
        admin_hdr = {"X-Admin-Token": r_login.json()["sessionToken"]}

        # Config API does not expose proxy options
        cfg = client.get("/api/v1/admin/config", headers=admin_hdr).json()["config"]
        assert "upstream_proxy" not in cfg
        assert "ezproxy_prefix" not in cfg

        # 4. Batch generate 3 API keys with daily limit = 2 papers/day
        r_batch = client.post(
            "/api/v1/admin/keys/batch",
            headers=admin_hdr,
            json={"count": 3, "dailyLimit": 2, "prefix": "lab"},
        )
        assert r_batch.status_code == 200
        created = r_batch.json()["created"]
        assert len(created) == 3
        assert all(k["key"].startswith("sia_") and k["dailyLimit"] == 2 for k in created)

        key_id = created[0]["id"]
        api_key = created[0]["key"]

        # Unauthenticated /api/v1/fetch now rejected (401), and API key cannot access admin API
        assert client.post("/api/v1/fetch", json={"url": "https://arxiv.org/abs/2401.00001"}).status_code == 401
        assert client.get("/api/v1/admin/keys", headers={"Authorization": f"Bearer {api_key}"}).status_code == 401

        # 5. Quota enforcement: 2 papers/day
        p1 = {"doi": "10.48550/arXiv.2401.00001", "url": "https://arxiv.org/abs/2401.00001", "needFullText": True, "needSi": False}
        p2 = {"doi": "10.48550/arXiv.2401.00002", "url": "https://arxiv.org/abs/2401.00002", "needFullText": True, "needSi": False}
        p3 = {"doi": "10.48550/arXiv.2401.00003", "url": "https://arxiv.org/abs/2401.00003", "needFullText": True, "needSi": False}
        p_miss = {"doi": "10.9999/not-found", "url": "https://example.invalid/missing", "needFullText": True, "needSi": False}

        # Paper 1 -> ok (usage = 1)
        assert client.post("/api/v1/fetch", json=p1, headers={"X-API-Key": api_key}).status_code == 200
        # Repeat Paper 1 same day -> still ok, no double counting (usage = 1)
        assert client.post("/api/v1/fetch", json=p1, headers={"X-API-Key": api_key}).status_code == 200
        # Missing paper (ok=False) -> does not consume quota (usage = 1)
        r_miss = client.post("/api/v1/fetch", json=p_miss, headers={"X-API-Key": api_key})
        assert r_miss.status_code == 200 and r_miss.json()["ok"] is False
        # Paper 2 -> ok (usage = 2)
        assert client.post("/api/v1/fetch", json=p2, headers={"X-API-Key": api_key}).status_code == 200
        # Paper 3 -> 429 Too Many Requests!
        r_over = client.post("/api/v1/fetch", json=p3, headers={"X-API-Key": api_key})
        assert r_over.status_code == 429

        # Increase daily limit to 3 -> Paper 3 succeeds!
        assert client.patch(f"/api/v1/admin/keys/{key_id}", headers=admin_hdr, json={"dailyLimit": 3}).status_code == 200
        assert client.post("/api/v1/fetch", json=p3, headers={"X-API-Key": api_key}).status_code == 200

        # Disable key -> 403 Forbidden
        assert client.patch(f"/api/v1/admin/keys/{key_id}", headers=admin_hdr, json={"enabled": False}).status_code == 200
        assert client.post("/api/v1/fetch", json=p1, headers={"X-API-Key": api_key}).status_code == 403

        # Update admin account
        r_acct = client.post(
            "/api/v1/admin/account",
            headers=admin_hdr,
            json={"currentPassword": "pw1234", "newUsername": "boss2", "newPassword": "newpw5678"},
        )
        assert r_acct.status_code == 200

    # 6. Verify persistence across restart
    restarted = create_app(settings=Settings(data_dir=tmp_path, api_key=""), http_client=MockPaperHttpClient())  # type: ignore[arg-type]
    with TestClient(restarted) as client2:
        assert client2.post("/api/v1/admin/login", json={"username": "boss2", "password": "newpw5678"}).status_code == 200
        assert client2.post("/api/v1/fetch", json=p1).status_code == 401


def test_admin_custom_cache_dir_hot_swap_and_persistence(tmp_path: Path):
    data_dir = tmp_path / "data"
    custom_cache = tmp_path / "custom_papers"
    settings = Settings(data_dir=data_dir, api_key="", response_mode="url")
    app = create_app(settings=settings, http_client=MockPaperHttpClient())  # type: ignore[arg-type]

    with TestClient(app) as client:
        r_setup = client.post("/api/v1/admin/setup", json={"username": "admin", "password": "pw1234"})
        assert r_setup.status_code == 200
        hdr = {"X-Admin-Token": r_setup.json()["sessionToken"]}

        r_upd = client.post("/api/v1/admin/config", headers=hdr, json={"cache_dir": str(custom_cache)})
        assert r_upd.status_code == 200
        assert Path(r_upd.json()["cacheStats"]["cacheDir"]) == custom_cache.resolve()

        # Fetch a paper and verify it is saved under custom_cache
        r_fetch = client.post(
            "/api/v1/fetch",
            json={"doi": "10.48550/arXiv.2401.00001", "url": "https://arxiv.org/abs/2401.00001", "needFullText": True, "needSi": False},
        )
        assert r_fetch.status_code == 200
        assert r_fetch.json()["ok"] is True
        assert any((custom_cache / "files").iterdir())
        assert not (data_dir / "cache" / "files").exists() or not any((data_dir / "cache" / "files").iterdir())

    # Restart preserves custom_cache
    restarted = create_app(settings=Settings(data_dir=data_dir, api_key=""), http_client=MockPaperHttpClient())  # type: ignore[arg-type]
    with TestClient(restarted) as client2:
        st = client2.get("/api/v1/admin/status").json()
        assert Path(st["cacheStats"]["cacheDir"]) == custom_cache.resolve()
        assert st["cacheStats"]["papers"] == 1
