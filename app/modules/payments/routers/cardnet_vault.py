from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.api.dependencies import Database
from app.modules.auth.repositories.authentication import limit
from app.modules.auth.schemas.authentication import Input
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.payments.routers.cardnet_qa import require_empty_body
from app.modules.payments.services import cardnet_vault as vault
from app.modules.pricing.services.quote import require_customer

router = APIRouter(prefix="/me/payment-methods/cardnet-qa", tags=["CardNET QA cards"], dependencies=[Depends(auth_ip_budget)])


class CardView(BaseModel):
    id: UUID
    brand: str
    last4: str
    expiry_month: int
    expiry_year: int
    is_default: bool
    status: Literal["active", "pending", "expired"]


class WalletView(BaseModel):
    available: bool
    cards: list[CardView]


class CaptureView(BaseModel):
    capture_url: str


class ActivationInput(Input):
    code: str = Field(pattern=r"^[A-Za-z0-9]{3,12}$")


@router.get("", response_model=WalletView)
async def cardnet_wallet(db: Database, identity: CurrentUser):
    await require_customer(db, identity.user.id)
    return await vault.wallet(db, identity.user.id)


@router.post("/start", response_model=CaptureView, dependencies=[Depends(require_empty_body)])
async def start_cardnet_registration(db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    await require_customer(db, actor.id)
    await limit(db, "cardnet_vault_start", str(actor.id), 8, 60)
    return {"capture_url": await vault.start(db, actor.id)}


@router.post("/sync", response_model=WalletView, dependencies=[Depends(require_empty_body)])
async def sync_cardnet_wallet(db: Database, identity: CurrentUser):
    await require_customer(db, identity.user.id)
    await limit(db, "cardnet_vault_sync", str(identity.user.id), 12, 60)
    return await vault.sync(db, identity.user.id)


@router.post("/{card_id}/default", response_model=WalletView, dependencies=[Depends(require_empty_body)])
async def default_cardnet_card(card_id: UUID, db: Database, identity: CurrentUser):
    await require_customer(db, identity.user.id)
    return await vault.choose_default(db, identity.user.id, card_id)


@router.post("/{card_id}/activate", response_model=WalletView)
async def activate_cardnet_card(card_id: UUID, data: ActivationInput, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    await require_customer(db, actor.id)
    await limit(db, "cardnet_vault_activate", str(actor.id), 5, 900)
    return await vault.activate(db, actor.id, card_id, data.code)
