from __future__ import annotations

import json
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
            # Mock Zotero API response for a valid key
            "https://api.zotero.org/keys/current": HttpResponse(
                url="https://api.zotero.org/keys/current",
                status_code=200,
                headers={"content-type": "application/json"},
                content=json.dumps({"key": "valid_zotero_key_123", "userID": 9876543, "username": "alice_scholar"}).encode("utf-8"),
            ),
            # Mock Zotero public user Atom XML
            "https://www.zotero.org/api/users/9876543": HttpResponse(
                url="https://www.zotero.org/api/users/9876543",
                status_code=200,
                headers={"content-type": "application/atom+xml"},
                content=b'<?xml version="1.0" encoding="utf-8"?><entry xmlns="http://www.w3.org/2005/Atom"><title>alice_scholar</title></entry>',
            ),
        }

    async def get(self, url: str, **kwargs) -> HttpResponse:
        extra_headers = kwargs.get("extra_headers") or {}
        if url == "https://api.zotero.org/keys/current":
            key_hdr = extra_headers.get("Zotero-API-Key")
            if key_hdr in ("valid_zotero_key_123", "bob_key"):
                return self.routes[url]
            return HttpResponse(
                url=url,
                status_code=403,
                headers={"content-type": "application/json"},
                content=b'{"error": "Invalid key"}',
            )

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
        # 1. Verify User UI and Admin UI have no proxy fields
        r_user_ui = client.get("/")
        assert r_user_ui.status_code == 200
        assert "Zotero SI Auto-Attach 用户中心" in r_user_ui.text
        assert "UPSTREAM_PROXY" not in r_user_ui.text

        r_admin_ui = client.get("/admin")
        assert r_admin_ui.status_code == 200
        assert "SI Auto-Attach 服务端管理后台" in r_admin_ui.text
        assert "UPSTREAM_PROXY" not in r_admin_ui.text
        assert "EZPROXY_PREFIX" not in r_admin_ui.text

        # 2. Before setup, admin endpoints reject
        assert client.get("/api/v1/admin/keys").status_code == 401
        st0 = client.get("/api/v1/admin/status").json()
        assert st0["adminConfigured"] is False
        assert st0["loggedIn"] is False

        # 3. Initial admin setup
        r_setup = client.post("/api/v1/admin/setup", json={"username": "boss", "password": "pw1234"})
        assert r_setup.status_code == 200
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
        assert cfg["allow_registration"] is True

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


def test_zotero_user_registration_and_idempotency(tmp_path: Path):
    settings = Settings(data_dir=tmp_path, api_key="", default_daily_limit=5, allow_registration=True)
    app = create_app(settings=settings, http_client=MockPaperHttpClient())  # type: ignore[arg-type]

    with TestClient(app) as client:
        # Check public status
        pub_st = client.get("/api/v1/public/status").json()
        assert pub_st["ok"] is True
        assert pub_st["allowRegistration"] is True
        assert pub_st["defaultDailyLimit"] == 5
        assert pub_st["totalUsers"] == 0

        # 1. Reject invalid Zotero Key
        r_invalid = client.post("/api/v1/auth/register-zotero", json={"zoteroKey": "bad_key_999"})
        assert r_invalid.status_code == 403
        assert "Zotero API Key 无效" in r_invalid.json()["detail"]

        # 2. Register with valid Zotero Key
        r_reg = client.post("/api/v1/auth/register-zotero", json={"zoteroKey": "valid_zotero_key_123"})
        assert r_reg.status_code == 200
        data = r_reg.json()
        assert data["ok"] is True
        assert data["isNew"] is True
        assert data["zoteroUsername"] == "alice_scholar"
        assert data["zoteroUserId"] == "9876543"
        assert data["dailyLimit"] == 5
        assert data["usageCount"] == 0
        assert data["remaining"] == 5
        user_api_key = data["apiKey"]
        assert user_api_key.startswith("sia_")

        # 3. Repeated registration with same Zotero account returns the SAME key (idempotent lookup)
        r_lookup = client.post("/api/v1/auth/register-zotero", json={"zoteroKey": "valid_zotero_key_123"})
        assert r_lookup.status_code == 200
        assert r_lookup.json()["isNew"] is False
        assert r_lookup.json()["apiKey"] == user_api_key

        # 4. Use the assigned API key to fetch papers
        p1 = {"doi": "10.48550/arXiv.2401.00001", "url": "https://arxiv.org/abs/2401.00001", "needFullText": True, "needSi": False}
        r_fetch = client.post("/api/v1/fetch", json=p1, headers={"Authorization": f"Bearer {user_api_key}"})
        assert r_fetch.status_code == 200

        # Look up again: usageCount should now be 1 and remaining should be 4
        r_lookup2 = client.post("/api/v1/auth/register-zotero", json={"zoteroKey": "valid_zotero_key_123"})
        assert r_lookup2.json()["usageCount"] == 1
        assert r_lookup2.json()["remaining"] == 4

        # 5. Check admin status and key list: shows source='zotero'
        r_setup = client.post("/api/v1/admin/setup", json={"username": "admin", "password": "adminpassword"})
        admin_token = r_setup.json()["sessionToken"]
        hdr = {"X-Admin-Token": admin_token}

        keys_res = client.get("/api/v1/admin/keys", headers=hdr).json()
        assert keys_res["summary"]["zoteroUsers"] == 1
        zotero_entry = next(k for k in keys_res["keys"] if k["source"] == "zotero")
        assert zotero_entry["zoteroUserId"] == "9876543"
        assert zotero_entry["zoteroUsername"] == "alice_scholar"

        # 6. Admin closes registration
        client.post("/api/v1/admin/config", headers=hdr, json={"allow_registration": False})

        # Existing user can still look up their key
        assert client.post("/api/v1/auth/register-zotero", json={"zoteroKey": "valid_zotero_key_123"}).status_code == 200

        # New user registration blocked
        mock_http: MockPaperHttpClient = client.app.state.http_client  # type: ignore[attr-defined]
        mock_http.routes["https://api.zotero.org/keys/current"] = HttpResponse(
            url="https://api.zotero.org/keys/current",
            status_code=200,
            headers={"content-type": "application/json"},
            content=json.dumps({"key": "bob_key", "userID": 55555, "username": "bob"}).encode("utf-8"),
        )
        r_blocked = client.post("/api/v1/auth/register-zotero", json={"zoteroKey": "bob_key"})
        assert r_blocked.status_code == 403
        assert "关闭新用户注册" in r_blocked.json()["detail"]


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


def test_strictly_one_zotero_account_one_key(tmp_path: Path):
    settings = Settings(data_dir=tmp_path, api_key="", default_daily_limit=10, allow_registration=True)
    mock_http = MockPaperHttpClient()

    # User Alice creates Zotero API key 1
    mock_http.routes["https://api.zotero.org/keys/current"] = HttpResponse(
        url="https://api.zotero.org/keys/current",
        status_code=200,
        headers={"content-type": "application/json"},
        content=json.dumps({"key": "alice_zotero_key_1", "userID": 777888, "username": "alice"}).encode("utf-8"),
    )

    app = create_app(settings=settings, http_client=mock_http)  # type: ignore[arg-type]
    with TestClient(app) as client:
        # Step 1: Alice registers with Zotero Key 1
        r1 = client.post("/api/v1/auth/register-zotero", json={"zoteroKey": "valid_zotero_key_123"})
        # In mock, valid_zotero_key_123 returns userID=9876543
        assert r1.status_code == 200
        data1 = r1.json()
        assert data1["isNew"] is True
        key1 = data1["apiKey"]

        # Step 2: Alice creates a second Zotero Key on zotero.org, both pointing to userID=9876543
        # Now mock returns the second key with same userID=9876543
        r2 = client.post("/api/v1/auth/register-zotero", json={"zoteroKey": "valid_zotero_key_123"})
        assert r2.status_code == 200
        data2 = r2.json()
        assert data2["isNew"] is False
        assert data2["apiKey"] == key1, "Must return the same server API key, not create a new one"

        # Step 3: Verify admin key list has only ONE entry for userID 9876543
        r_setup = client.post("/api/v1/admin/setup", json={"username": "admin", "password": "adminpassword"})
        admin_hdr = {"X-Admin-Token": r_setup.json()["sessionToken"]}
        keys = client.get("/api/v1/admin/keys", headers=admin_hdr).json()["keys"]
        zotero_keys = [k for k in keys if k.get("zoteroUserId") == "777888"]
        assert len(zotero_keys) == 1, "There must strictly be only 1 API key for this Zotero account"
