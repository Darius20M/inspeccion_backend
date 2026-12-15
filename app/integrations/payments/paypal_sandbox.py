from uuid import NAMESPACE_URL, UUID, uuid5

import httpx
from fastapi import HTTPException

from app.core.config import get_settings

API = "https://api-m.sandbox.paypal.com"


def unavailable() -> HTTPException:
    return HTTPException(503, detail={"code": "PAYPAL_SANDBOX_UNAVAILABLE"})


def configured() -> bool:
    settings = get_settings()
    return bool(
        settings.app_env in {"dev", "qa"} and settings.paypal_sandbox_enabled
        and settings.paypal_sandbox_client_id and settings.paypal_sandbox_client_secret
        and settings.paypal_sandbox_client_id.get_secret_value().strip()
        and settings.paypal_sandbox_client_secret.get_secret_value().strip()
    )


async def request(
    method: str, path: str, *, payload: dict | None = None, quote_id: UUID | None = None, operation: str = "",
) -> dict:
    settings = get_settings()
    if not configured():
        raise unavailable()
    try:
        async with httpx.AsyncClient(base_url=API, timeout=8) as client:
            token = await client.post(
                "/v1/oauth2/token", data={"grant_type": "client_credentials"},
                auth=(settings.paypal_sandbox_client_id.get_secret_value().strip(),
                      settings.paypal_sandbox_client_secret.get_secret_value().strip()),
            )
            token.raise_for_status()
            headers = {"Authorization": f"Bearer {token.json()['access_token']}", "Prefer": "return=representation"}
            if quote_id:
                headers["PayPal-Request-Id"] = str(uuid5(NAMESPACE_URL, f"chequeao/paypal/{quote_id}/{operation}"))
            response = await client.request(method, path, json=payload, headers=headers)
            if response.status_code == 422 and operation in {"authorize", "void"}:
                issues = {row.get("issue") for row in response.json().get("details", [])}
                if operation == "authorize" and "ORDER_NOT_APPROVED" in issues:
                    raise HTTPException(409, detail={"code": "PAYPAL_APPROVAL_REQUIRED"})
                if operation == "void" and "AUTHORIZATION_ALREADY_VOIDED" in issues:
                    return {}
            response.raise_for_status()
            if not response.content:
                return {}
            result = response.json()
            if isinstance(result, dict):
                return result
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
        pass
    raise unavailable()
