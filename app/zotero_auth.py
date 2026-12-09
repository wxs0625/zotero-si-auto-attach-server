from __future__ import annotations

import json
import logging
import re
import xml.etree.ElementTree as ET
from typing import Optional

from app.http_client import HttpClient

logger = logging.getLogger(__name__)

ZOTERO_KEYS_URL = "https://api.zotero.org/keys/current"
ZOTERO_USER_ATOM_URL = "https://www.zotero.org/api/users/{user_id}"


async def verify_zotero_key(key: str, http_client: HttpClient) -> dict:
    clean_key = (key or "").strip()
    if not clean_key:
        return {"ok": False, "status": 400, "error": "请输入有效的 Zotero API Key"}

    headers = {
        "Zotero-API-Key": clean_key,
        "Zotero-API-Version": "3",
        "Accept": "application/json",
    }
    try:
        resp = await http_client.get(
            ZOTERO_KEYS_URL,
            accept="application/json",
            extra_headers=headers,
            use_ezproxy=False,
            prefer_curl=False,
        )
    except Exception as exc:
        logger.warning("Error connecting to Zotero API: %s", exc)
        return {"ok": False, "status": 502, "error": f"连接 Zotero 官方 API 超时或失败: {exc}"}

    if resp.status_code == 200:
        try:
            data = json.loads(resp.text)
            user_id = str(data.get("userID") or "").strip()
            username = str(data.get("username") or "").strip() or f"user_{user_id}"
            if not user_id:
                return {"ok": False, "status": 500, "error": "Zotero 响应缺少 userID 字段"}
            return {
                "ok": True,
                "status": 200,
                "userId": user_id,
                "username": username,
                "method": "api_key",
            }
        except Exception as exc:
            return {"ok": False, "status": 500, "error": f"解析 Zotero 响应失败: {exc}"}

    if resp.status_code in (401, 403):
        return {
            "ok": False,
            "status": 403,
            "error": "Zotero API Key 无效或未授权，请检查密钥是否正确（可在 zotero.org/settings/keys 创建只读密钥）",
        }

    return {
        "ok": False,
        "status": resp.status_code,
        "error": f"Zotero 官方 API 返回错误 (HTTP {resp.status_code}): {resp.text[:120]}",
    }


async def verify_zotero_user_id(user_id: str, http_client: HttpClient) -> dict:
    clean_id = (user_id or "").strip()
    if not re.match(r"^\d{1,12}$", clean_id):
        return {"ok": False, "status": 400, "error": "Zotero User ID 必须为纯数字"}

    url = ZOTERO_USER_ATOM_URL.format(user_id=clean_id)
    try:
        resp = await http_client.get(
            url,
            accept="application/atom+xml,text/xml,*/*",
            use_ezproxy=False,
            prefer_curl=False,
        )
    except Exception as exc:
        return {"ok": False, "status": 502, "error": f"连接 Zotero 官方 API 失败: {exc}"}

    if resp.status_code == 200:
        try:
            root = ET.fromstring(resp.text)
            title = root.find("{http://www.w3.org/2005/Atom}title")
            username = (title.text or "").strip() if title is not None else ""
            return {
                "ok": True,
                "status": 200,
                "userId": clean_id,
                "username": username or f"user_{clean_id}",
                "method": "user_id",
            }
        except Exception as exc:
            return {"ok": False, "status": 500, "error": f"解析 Zotero 响应失败: {exc}"}

    if resp.status_code == 404:
        return {
            "ok": False,
            "status": 404,
            "error": f"未找到公开的 Zotero User ID {clean_id}。如您的库未公开，请推荐使用 Zotero API Key 注册（无需公开资料）。",
        }

    return {
        "ok": False,
        "status": resp.status_code,
        "error": f"Zotero 官方接口返回 HTTP {resp.status_code}",
    }


async def verify_zotero_account(
    *,
    key: Optional[str] = None,
    user_id: Optional[str] = None,
    http_client: HttpClient,
) -> dict:
    # Authenticating with Zotero API Key ensures proof of account ownership
    if key and key.strip():
        return await verify_zotero_key(key.strip(), http_client)
    if user_id and user_id.strip():
        return await verify_zotero_user_id(user_id.strip(), http_client)
    return {"ok": False, "status": 400, "error": "请提供有效的 Zotero API Key（可在 zotero.org/settings/keys 免费创建）"}
