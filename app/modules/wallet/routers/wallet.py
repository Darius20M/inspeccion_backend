from datetime import UTC
from email.utils import parsedate_to_datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from starlette.concurrency import run_in_threadpool

from app.api.dependencies import Database
from app.core.config import get_settings
from app.integrations.wallet import apple
from app.modules.auth.repositories.authentication import limit
from app.modules.auth.services.authentication import confirm_current_session, request_ip
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.providers.schemas.provider import PublicProviderProfile
from app.modules.providers.services.public_profile import public_profile
from app.modules.wallet.models.wallet import WalletDevice, WalletPass
from app.modules.wallet.schemas.wallet import AppleRegistration, IssuedWalletPass, WalletOverview, WalletPassInput
from app.modules.wallet.services import cards
from app.modules.wallet.services.art import mark
from app.modules.wallet.services.content import card_content
from app.modules.wallet.services.documents import google_banner
from app.modules.wallet.services.tokens import apple_token, same, valid_download

router = APIRouter(tags=["wallet"], dependencies=[Depends(auth_ip_budget)])
# Apple, Google and the phone's own browser call these, without the key of the app.
public = APIRouter(prefix="/wallet", tags=["wallet"])


@router.get("/me/wallet/passes", response_model=WalletOverview)
async def read_wallet(db: Database, identity: CurrentUser):
    return await cards.overview(db, identity.user.id)


@router.post("/me/wallet/passes", response_model=IssuedWalletPass)
async def issue_wallet_pass(data: WalletPassInput, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    await limit(db, "wallet_pass_issue", str(actor.id), 30, 3600)
    return await cards.issue(db, actor.id, data)


@router.delete("/me/wallet/passes/{card_id}", status_code=204, response_class=Response)
async def retire_wallet_pass(card_id: UUID, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    await cards.retire_card(db, actor.id, card_id)
    return Response(status_code=204)


@router.get("/wallet/profiles/{token}", response_model=PublicProviderProfile)
async def read_scanned_profile(token: str, request: Request, response: Response, db: Database):
    await limit(db, "wallet_profile_view_ip", request_ip(request), 120, 900)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return await public_profile(db, await cards.scanned_provider(db, token))


def pass_response(contents: bytes, card: WalletPass) -> Response:
    return Response(contents, media_type=apple.MIME, headers={
        "Content-Disposition": 'inline; filename="chequeao.pkpass"', "Cache-Control": "private, no-store",
        "Last-Modified": apple.http_date(card.updated_at)})


def require_apple(pass_type: str | None = None) -> None:
    if not apple.apple_ready() or pass_type not in (None, get_settings().apple_wallet_pass_type_id):
        raise cards.missing()


@public.get("/logo.png", response_class=Response)
def read_logo():
    return Response(mark(660), media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


@public.get("/art/{token}.png", response_class=Response)
async def read_banner(token: str, request: Request, db: Database):
    await limit(db, "wallet_art_ip", request_ip(request), 300, 900)
    card = await cards.scanned_card(db, token)
    if card is None:
        raise cards.missing()
    picture = await run_in_threadpool(google_banner, await card_content(db, card))
    return Response(picture, media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})


@public.get("/passes/{card_id}.pkpass", response_class=Response)
async def download_pass(card_id: UUID, db: Database, expires: int, signature: Annotated[str, Query(max_length=64)]):
    require_apple()
    if not valid_download(card_id, expires, signature):
        raise cards.missing("WALLET_LINK_EXPIRED", 410)
    card = await db.get(WalletPass, card_id)
    if card is None or card.revoked_at:
        raise cards.missing()
    return pass_response(await cards.apple_file(db, card), card)


async def apple_card(pass_type: str, serial: UUID, db: Database, authorization: Annotated[str, Header()] = "") -> WalletPass:
    """Apple identifies the phone with the token written inside the card."""
    require_apple(pass_type)
    scheme, _, supplied = authorization.partition(" ")
    card = await db.get(WalletPass, serial)
    if scheme != "ApplePass" or card is None or not same(supplied, apple_token(serial)):
        raise HTTPException(401, detail={"code": "WALLET_TOKEN_INVALID"})
    return card


AppleCard = Annotated[WalletPass, Depends(apple_card)]


@public.post("/apple/v1/devices/{device_id}/registrations/{pass_type}/{serial}", response_class=Response)
async def register(device_id: Annotated[str, "Library identifier"], data: AppleRegistration, db: Database, card: AppleCard):
    if len(device_id) > 100:
        raise cards.missing()
    return Response(status_code=201 if await cards.register_device(db, card, device_id, data.pushToken) else 200)


@public.delete("/apple/v1/devices/{device_id}/registrations/{pass_type}/{serial}", response_class=Response)
async def unregister(device_id: str, db: Database, card: AppleCard):
    if known := await db.get(WalletDevice, (device_id, card.id)):
        await db.delete(known)
    return Response(status_code=200)


@public.get("/apple/v1/devices/{device_id}/registrations/{pass_type}")
async def list_updates(device_id: str, pass_type: str, request: Request, db: Database,
                       passesUpdatedSince: Annotated[int | None, Query(ge=0)] = None):
    require_apple(pass_type)
    await limit(db, "wallet_updates_ip", request_ip(request), 300, 900)
    found = await cards.device_updates(db, device_id, passesUpdatedSince)
    return {"serialNumbers": found[0], "lastUpdated": str(found[1])} if found else Response(status_code=204)


@public.get("/apple/v1/passes/{pass_type}/{serial}", response_class=Response)
async def read_latest(db: Database, card: AppleCard, if_modified_since: Annotated[str | None, Header()] = None):
    if if_modified_since:
        try:
            if card.updated_at.astimezone(UTC).replace(microsecond=0) <= parsedate_to_datetime(if_modified_since):
                return Response(status_code=304)
        except (TypeError, ValueError):
            pass
    return pass_response(await cards.apple_file(db, card), card)


@public.post("/apple/v1/log", response_class=Response)
async def read_device_log():
    # Apple requires the address. The messages come from anyone, so they are not kept.
    return Response(status_code=200)
