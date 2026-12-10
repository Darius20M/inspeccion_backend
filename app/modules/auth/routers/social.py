from typing import Annotated, Literal
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import StringConstraints

from app.api.dependencies import Database
from app.modules.auth.schemas.authentication import ExistingPassword, Input, LegalVersion, MfaChallenge, Opaque, Tokens
from app.modules.auth.services.authorization import auth_ip_budget
from app.modules.auth.services.social import Provider, finish_social, provider_config, receive_callback, social_error, start_social

router = APIRouter(prefix="/auth/social", tags=["social"])
guarded = [Depends(auth_ip_budget)]
Target = Literal["browser", "mobile"]


class SocialStart(Input):
    target: Target
    proof_hash: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class SocialFinish(Input):
    proof: Opaque
    state: Opaque
    legal_version: LegalVersion | None = None
    password: ExistingPassword | None = None


@router.get("/providers", dependencies=guarded)
async def social_providers(target: Target):
    return {"google": provider_config("google", target) is not None, "apple": provider_config("apple", target) is not None}


@router.post("/{provider}/start", dependencies=guarded)
async def start(provider: Provider, data: SocialStart, db: Database):
    return {"authorization_url": await start_social(db, provider, data.target, data.proof_hash)}


@router.api_route("/{provider}/callback", methods=["GET", "POST"], include_in_schema=False)
async def receive(provider: Provider, request: Request, db: Database):
    if request.method == "POST":
        if provider != "apple" or request.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded":
            raise social_error()
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > 16384:
                raise social_error()
        try:
            values = parse_qs(data.decode(), max_num_fields=12)
        except (ValueError, UnicodeError):
            raise social_error() from None
        fields = {key: value[0] for key, value in values.items() if len(value) == 1}
    else:
        if provider != "google":
            raise social_error()
        fields = request.query_params
    state, code, apple_user = fields.get("state"), fields.get("code"), fields.get("user")
    if not state or not 32 <= len(state) <= 160 or (code and len(code) > 4096):
        raise social_error()
    destination = await receive_callback(db, provider, state, code, apple_user)
    return RedirectResponse(destination, status_code=303, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@router.post("/{provider}/finish", dependencies=guarded, response_model=Tokens | MfaChallenge, response_model_exclude_none=True)
async def finish(provider: Provider, data: SocialFinish, request: Request, response: Response, db: Database):
    return await finish_social(db, provider, data, request, response)
