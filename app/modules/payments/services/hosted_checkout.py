from typing import Literal

from pydantic import HttpUrl

from app.core.config import get_settings

HostedClient = Literal["web", "native"]
RETURN_PATH = "/paypal-retorno"  # Keep the callback path for active PayPal sessions.


def valid_origin(origin: HttpUrl | None) -> str | None:
    if (not origin or origin.path not in {None, "/"} or origin.username or origin.password
        or origin.query or origin.fragment):
        return None
    local_dev = get_settings().app_env == "dev" and origin.host in {"localhost", "127.0.0.1", "[::1]"}
    if origin.scheme == "http" and not local_dev:
        return None
    return str(origin).rstrip("/")


def app_return_url(client: HostedClient, web_origin: HttpUrl | None) -> str | None:
    if client == "native":
        return "chequeao:/" + RETURN_PATH
    origin = valid_origin(web_origin)
    return origin + RETURN_PATH if origin else None
