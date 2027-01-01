"""Cards of Google Wallet through its REST API.

The object is created first, so the link to add it only carries its identifier: a link with the whole card goes
over the length that browsers accept. https://developers.google.com/wallet/generic
"""
from datetime import datetime, timedelta

import httpx
import jwt

from app.core.config import get_settings
from app.core.security import now

API = "https://walletobjects.googleapis.com/walletobjects/v1"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/wallet_object.issuer"
_access: tuple[str, datetime] | None = None
_classes: set[str] = set()


class GoogleWalletError(Exception):
    pass


def google_ready() -> bool:
    settings = get_settings()
    return settings.wallet_ready and all((
        settings.google_wallet_issuer_id, settings.google_wallet_service_account, settings.google_wallet_private_key))


def signed(claims: dict) -> str:
    settings = get_settings()
    return jwt.encode({"iss": settings.google_wallet_service_account, "iat": now(), **claims},
                      settings.google_wallet_private_key.get_secret_value().replace("\\n", "\n"), algorithm="RS256")


async def access_token(client: httpx.AsyncClient) -> str:
    global _access
    if _access is None or _access[1] <= now():
        response = await client.post(TOKEN_URL, data={
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": signed({"aud": TOKEN_URL, "scope": SCOPE, "exp": now() + timedelta(minutes=55)})})
        if not response.is_success:
            raise GoogleWalletError(f"token {response.status_code}")
        _access = (response.json()["access_token"], now() + timedelta(minutes=50))
    return _access[0]


async def upsert(client: httpx.AsyncClient, resource: str, body: dict) -> None:
    headers = {"Authorization": "Bearer " + await access_token(client)}
    response = await client.put(f"{API}/{resource}/{body['id']}", json=body, headers=headers)
    if response.status_code == 404:
        response = await client.post(f"{API}/{resource}", json=body, headers=headers)
    if not response.is_success:
        raise GoogleWalletError(f"{resource} {response.status_code}")


async def save(card_class: dict, card: dict) -> None:
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            if card_class["id"] not in _classes:
                await upsert(client, "genericClass", card_class)
                _classes.add(card_class["id"])
            await upsert(client, "genericObject", card)
    except (httpx.HTTPError, KeyError, ValueError) as error:
        raise GoogleWalletError(type(error).__name__) from None


def save_url(card: dict) -> str:
    return "https://pay.google.com/gp/v/save/" + signed({
        "aud": "google", "typ": "savetowallet", "origins": [str(get_settings().wallet_web_origin).rstrip("/")],
        "payload": {"genericObjects": [{"id": card["id"], "classId": card["classId"]}]},
    })
