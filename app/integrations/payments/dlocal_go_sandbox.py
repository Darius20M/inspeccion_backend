import hashlib
import hmac
import re
from decimal import Decimal

import httpx
from fastapi import HTTPException

from app.core.config import get_settings

API = "https://api-sbx.dlocalgo.com"


def credentials() -> tuple[str, str] | None:
    settings = get_settings()
    if settings.app_env not in {"dev", "qa"} or not settings.dlocal_go_sandbox_enabled:
        return None
    if not settings.dlocal_go_sandbox_api_key or not settings.dlocal_go_sandbox_secret_key:
        return None
    key = settings.dlocal_go_sandbox_api_key.get_secret_value().strip()
    secret = settings.dlocal_go_sandbox_secret_key.get_secret_value().strip()
    return (key, secret) if key and secret else None


def unavailable() -> HTTPException:
    return HTTPException(503, detail={"code": "DLOCAL_GO_SANDBOX_UNAVAILABLE"})


def signed(body: bytes, header: str) -> bool:
    keys = credentials()
    signature = re.fullmatch(r"V2-HMAC-SHA256,\s*Signature:\s*([0-9a-fA-F]{64})", header)
    if not keys or not signature:
        return False
    key, secret = keys
    expected = hmac.digest(secret.encode(), key.encode() + body, hashlib.sha256)
    return hmac.compare_digest(expected, bytes.fromhex(signature[1]))


async def request(method: str, path: str, payload: dict | None = None, *, reject_code: str | None = None) -> dict:
    keys = credentials()
    if not keys:
        raise unavailable()
    try:
        async with httpx.AsyncClient(base_url=API, timeout=8) as client:
            response = await client.request(method, path, json=payload,
                                            headers={"Authorization": "Bearer " + ":".join(keys)})
        if response.is_success:
            body = response.json(parse_float=Decimal)
            if isinstance(body, dict):
                return body
        if reject_code and response.status_code in {400, 402, 422}:
            # These responses are definitive rejections from the gateway, not network failures.
            if path == "/v1/cards":
                try:
                    details = response.json()
                except ValueError:
                    details = {}
                if isinstance(details, dict) and details.get("code") in {201, 5001}:
                    raise HTTPException(422, detail={"code": "CARD_DOCUMENT_INVALID"})
            raise HTTPException(422, detail={"code": reject_code})
    except (httpx.HTTPError, ValueError):
        pass
    raise unavailable()
