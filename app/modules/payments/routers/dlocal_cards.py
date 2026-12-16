from secrets import token_urlsafe
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.api.dependencies import Database
from app.core.config import get_settings
from app.modules.auth.repositories.authentication import limit
from app.modules.auth.schemas.authentication import Input
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.checkout.services.cancellation import require_acceptance
from app.modules.checkout.services.fulfillment import owned_quote
from app.modules.payments.services import dlocal_card_form, dlocal_cards, dlocal_go_sandbox as dlocal, dlocal_saved_payment
from app.modules.payments.services.card_issuers import CardIssuer, CardTier
from app.modules.payments.services.hosted_checkout import HostedClient, valid_origin
from app.modules.platform.settings import require_module
from app.modules.pricing.services.quote import require_customer
from app.modules.users.models.user import User

router = APIRouter(tags=["saved cards"])
FORM = "/payment/card-setup"


class SavedOrderView(BaseModel):
    ready: bool
    approval_url: str | None = None
    return_url: str | None = None


class SaveCardInput(dlocal_cards.CardEnrollment):
    setup_code: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")
    issuer: CardIssuer | None = None
    card_tier: CardTier | None = None


class CardholderInput(Input):
    holder_name: dlocal_cards.NAME


def native_card_origin() -> str | None:
    settings = get_settings()
    preview = valid_origin(settings.dlocal_go_sandbox_native_card_origin) if settings.app_env != "prod" else None
    for origin in (preview, dlocal.public_origin()):
        if origin and origin.startswith("https://") and urlsplit(origin).hostname not in {"localhost", "127.0.0.1", "::1"}:
            return origin
    return None


@router.patch("/me/payment-methods/cards/{card_id}/holder", dependencies=[Depends(auth_ip_budget)])
async def set_saved_card_holder(card_id: UUID, data: CardholderInput, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    await require_customer(db, actor.id)
    await limit(db, "dlocal_card_holder", str(actor.id), 10, 60)
    return await dlocal_cards.record_holder(db, actor.id, card_id, data.holder_name)


@router.post("/me/payment-methods/cards/start", dependencies=[Depends(auth_ip_budget)])
async def start_card_setup(db: Database, identity: CurrentUser, theme: Literal["light", "dark"] = "light",
                           client: HostedClient = "web"):
    actor = await confirm_current_session(db, identity)
    await require_customer(db, actor.id)
    await limit(db, "dlocal_card_setup", str(actor.id), 8, 300)
    origin = native_card_origin() if client == "native" else dlocal.public_origin()
    if not origin:
        if client == "native":
            raise HTTPException(503, detail={"code": "CARD_SETUP_HTTPS_REQUIRED"})
        raise dlocal_cards.unavailable()
    code = await dlocal_cards.start(db, actor)
    return {"capture_url": f"{origin}/api/v1{FORM}?theme={theme}#{code}"}


@router.get(FORM, include_in_schema=False)
async def card_setup_form(theme: Literal["light", "dark"] = "light", country: dlocal_cards.CardCountry = "DO"):
    if not dlocal_cards.configured():
        raise dlocal_cards.unavailable()
    settings = get_settings()
    origin = valid_origin(settings.dlocal_go_sandbox_web_origin)
    return dlocal_card_form.render(token_urlsafe(20), settings.dlocal_go_smartfields_key.get_secret_value(),
                                  theme, origin, country)


@router.post(FORM, include_in_schema=False)
async def save_card(data: SaveCardInput, request: Request, response: Response, db: Database):
    allowed_origins = {origin for origin in (dlocal.public_origin(), native_card_origin()) if origin}
    if request.headers.get("origin") not in allowed_origins:
        raise dlocal_cards.unavailable()
    row, _ = await dlocal_cards.setup(db, data.setup_code)
    await limit(db, "dlocal_card_token", str(row.customer_id), 10, 300)
    enrollment = dlocal_cards.CardEnrollment.model_validate(data.model_dump(exclude={"setup_code", "issuer", "card_tier"}))
    card = await dlocal_cards.finish(db, data.setup_code, enrollment, issuer=data.issuer, card_tier=data.card_tier)
    response.headers["Cache-Control"] = "no-store"
    return {"id": card["id"]}


@router.post("/checkout-quotes/{quote_id}/saved-card/{card_id}", response_model=SavedOrderView,
             dependencies=[Depends(auth_ip_budget), Depends(require_module("customer_booking"))])
async def start_saved_card_payment(quote_id: UUID, card_id: UUID, db: Database, identity: CurrentUser,
                                   client: HostedClient = "web"):
    actor = await confirm_current_session(db, identity)
    await require_customer(db, actor.id)
    await limit(db, "dlocal_saved_card_pay", str(actor.id), 10, 60)
    quote = await owned_quote(db, quote_id, actor.id, lock=True)
    require_acceptance(quote)
    await db.get_one(User, actor.id, with_for_update=True)
    order, held = await dlocal_saved_payment.start(db, quote, actor, card_id, client)
    return SavedOrderView(ready=held, approval_url=None if held else order.approval_url or None,
                          return_url=dlocal.app_return_url(client))
