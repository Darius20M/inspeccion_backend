from dataclasses import dataclass
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from starlette.concurrency import run_in_threadpool

from app.core.config import Settings

QA_BASE = "https://labservicios.cardnet.com.do"
HOSTED_CHECKOUT = f"{QA_BASE}/authorize"
SESSION_KEY = re.compile(r"[A-Za-z0-9_-]{16,100}\Z")
SESSION_ID = re.compile(r"[A-Za-z0-9_-]{16,100}\Z")
RESPONSE_CODE = re.compile(r"[A-Z0-9]{2}\Z")


class CardnetUnavailable(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


@dataclass(frozen=True)
class HostedSession:
    id: str
    key: str


@dataclass(frozen=True)
class AuthorizationResult:
    status: str
    code: str | None = None


def request_json(path: str, payload: dict | None = None, authorization: str | None = None) -> dict | None:
    # The session lookup puts a private key in the query string. Keep URLs and gateway bodies out of logs.
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    if authorization:
        headers["Authorization"] = authorization
    request = Request(f"{QA_BASE}{path}", data=data, headers=headers)
    try:
        with build_opener(NoRedirect()).open(request, timeout=10) as response:
            result = json.loads(response.read(32_769))
    except HTTPError as error:
        if payload is None and error.code == 404:
            return None
        raise CardnetUnavailable from None
    except (URLError, TimeoutError, OSError, ValueError):
        raise CardnetUnavailable from None
    if not isinstance(result, dict):
        raise CardnetUnavailable
    return result


async def open_session(settings: Settings, *, order: str, transaction: str, total_minor: int,
                       tax_minor: int, return_url: str) -> HostedSession:
    result = await run_in_threadpool(request_json, "/sessions", {
        "TransactionType": "0100", "CurrencyCode": "214", "AcquiringInstitutionCode": "349",
        "MerchantType": settings.cardnet_qa_merchant_type, "MerchantNumber": settings.cardnet_qa_merchant,
        "MerchantTerminal": settings.cardnet_qa_terminal, "MerchantName": "CHEQUEALO QA", "PageLanguaje": "ESP",
        "OrdenId": order, "TransactionId": transaction, "Amount": f"{total_minor:012d}", "Tax": f"{tax_minor:012d}",
        "ReturnUrl": return_url, "CancelUrl": return_url,
    })
    try:
        identifier = result["SESSION"]
        key = result["session-key"]
        if (not isinstance(identifier, str) or not SESSION_ID.fullmatch(identifier)
                or not isinstance(key, str) or not SESSION_KEY.fullmatch(key)):
            raise ValueError
    except (KeyError, TypeError, ValueError, AttributeError):
        raise CardnetUnavailable from None
    return HostedSession(identifier, key)


async def authorization(session: HostedSession, *, order: str, transaction: str) -> AuthorizationResult:
    result = await run_in_threadpool(request_json, f"/sessions/{session.id}?{urlencode({'sk': session.key})}")
    payload = {key.lower(): value for key, value in (result or {}).items()}
    code = payload.get("responsecode")
    if code is None or code in ("", "09", "91", "96"):
        return AuthorizationResult("pending")
    if not isinstance(code, str) or not RESPONSE_CODE.fullmatch(code):
        raise CardnetUnavailable
    if str(payload.get("ordenid")) != order or str(payload.get("transactionid")) != transaction:
        raise CardnetUnavailable
    if code == "00":
        if not payload.get("txtoken") or not payload.get("authorizationcode"):
            raise CardnetUnavailable
        return AuthorizationResult("authorized", code)
    return AuthorizationResult("declined", code)
