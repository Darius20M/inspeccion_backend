import re
from base64 import b64encode
from urllib.parse import urlencode, urlsplit

from starlette.concurrency import run_in_threadpool

from app.core.security import secret
from app.integrations.payments.cardnet_qa import CardnetUnavailable, QA_BASE, request_json

API_PATH = "/servicios/tokens/v1/api"
CAPTURE_PATHS = {"/servicios/tokens/v1/capture", "/servicios/tokens/capture"}
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{8,150}\Z")


class ActivationRejected(Exception):
    pass


async def customer(path: str = "", payload: dict | None = None, *, activating: bool = False) -> dict:
    key = b64encode((secret("cardnet_qa_vault_private_key") + ":").encode()).decode()
    result = await run_in_threadpool(request_json, f"{API_PATH}/customer{path}", payload, f"Basic {key}")
    if result and result.get("Errors") and activating:
        raise ActivationRejected
    body = (result or {}).get("Response")
    if not isinstance(body, dict) or result.get("Errors"):
        raise CardnetUnavailable
    return body


def capture_url(body: dict) -> str:
    raw = body.get("CaptureURL")
    unique = body.get("UniqueID")
    if not isinstance(raw, str) or not isinstance(unique, str) or not IDENTIFIER.fullmatch(unique):
        raise CardnetUnavailable
    try:
        url = urlsplit(raw)
    except ValueError:
        raise CardnetUnavailable from None
    if f"{url.scheme}://{url.netloc}" != QA_BASE or url.path.lower() not in CAPTURE_PATHS or url.query or url.fragment:
        raise CardnetUnavailable
    params = urlencode({"key": secret("cardnet_qa_vault_public_key"), "session_id": unique})
    return f"{QA_BASE}{url.path}?{params}"
