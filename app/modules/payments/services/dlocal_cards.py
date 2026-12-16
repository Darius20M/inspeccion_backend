import re
from datetime import timedelta
from secrets import token_urlsafe
from typing import Annotated, Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import EmailStr, Field, StringConstraints, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import cipher, digest, now
from app.integrations.payments import dlocal_go_sandbox as gateway
from app.modules.auth.schemas.authentication import Input
from app.modules.payments.models.payment import DLocalCardSetup, DLocalSavedCard
from app.modules.payments.services import dlocal_go_sandbox as dlocal
from app.modules.payments.services.card_issuers import CardIssuer, CardTier
from app.modules.users.models.user import User

BRANDS = {"VI": ("visa", "Visa"), "VD": ("visa", "Visa"), "MC": ("mastercard", "Mastercard"),
          "MD": ("mastercard", "Mastercard"), "AE": ("amex", "American Express")}
NAME = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
CardCountry = Literal["DO", "UY"]


class CardEnrollment(Input):
    country: CardCountry
    token: str = Field(min_length=12, max_length=256, pattern=r"^[A-Za-z0-9_-]+$")
    cardholder_first_name: NAME
    cardholder_last_name: NAME
    cardholder_document_type: Literal["CIE", "RNC", "CI", "PASS"]
    cardholder_document: str = Field(pattern=r"^[A-Za-z0-9]{4,30}$")
    cardholder_email: EmailStr

    @model_validator(mode="after")
    def check_document(self):
        # dLocal Go DO checkout/API accept CIE (cédula) and RNC; UY uses CI.
        supported = {"DO": {"CIE", "RNC"}, "UY": {"CI"}}
        if self.cardholder_document_type not in supported[self.country]:
            raise ValueError("Document type does not match cardholder country")
        return self


def configured() -> bool:
    settings = get_settings()
    return bool(dlocal.configured() and settings.dlocal_go_smartfields_key and settings.dlocal_go_card_encryption_key)


def unavailable() -> HTTPException:
    return HTTPException(503, detail={"code": "CARD_SETUP_UNAVAILABLE"})


def encryption():
    return cipher("dlocal_go_card_encryption_key")


def usable(card: DLocalSavedCard) -> bool:
    today = now()
    return (card.expiry_year, card.expiry_month) >= (today.year, today.month)


def method(card: DLocalSavedCard) -> dict:
    _, label = next((entry for entry in BRANDS.values() if entry[0] == card.brand), ("card", "Tarjeta"))
    return {"id": str(card.id), "label": label, "brand": card.brand, "last4": card.last4,
            "expiry_month": card.expiry_month, "expiry_year": card.expiry_year, "live": True,
            **({"holder_name": card.holder_name} if card.holder_name else {}),
            **({"issuer": card.issuer} if card.issuer else {}),
            **({"card_tier": card.card_tier} if card.card_tier else {})}


async def methods(db: AsyncSession, user_id: UUID) -> list[dict]:
    if not configured():
        return []
    rows = await db.scalars(select(DLocalSavedCard).where(DLocalSavedCard.customer_id == user_id)
                            .order_by(DLocalSavedCard.created_at.desc(), DLocalSavedCard.id))
    return [method(row) for row in rows if usable(row)]


async def record_holder(db: AsyncSession, user_id: UUID, card_id: UUID, holder_name: str) -> dict:
    card = await db.scalar(select(DLocalSavedCard).where(
        DLocalSavedCard.id == card_id, DLocalSavedCard.customer_id == user_id,
    ).with_for_update())
    if card is None:
        raise HTTPException(404, detail={"code": "PAYMENT_METHOD_NOT_FOUND"})
    name = " ".join(holder_name.split())
    if card.holder_name is not None and card.holder_name != name:
        raise HTTPException(409, detail={"code": "CARD_HOLDER_ALREADY_SET"})
    card.holder_name = name
    return method(card)


async def start(db: AsyncSession, user: User) -> str:
    if not configured():
        raise unavailable()
    code = token_urlsafe(32)
    db.add(DLocalCardSetup(code_digest=digest(code), customer_id=user.id, expires_at=now() + timedelta(minutes=10)))
    return code


async def setup(db: AsyncSession, code: str, *, lock: bool = False) -> tuple[DLocalCardSetup, User]:
    if not configured():
        raise unavailable()
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", code):
        raise HTTPException(404)
    row = await db.get(DLocalCardSetup, digest(code), with_for_update=lock)
    user = await db.get(User, row.customer_id) if row else None
    if row is None or row.expires_at <= now() or user is None or not user.active or not user.email_verified_at:
        raise HTTPException(404, detail={"code": "CARD_SETUP_EXPIRED"})
    return row, user


async def finish(db: AsyncSession, code: str, data: CardEnrollment, *, issuer: CardIssuer | None = None,
                 card_tier: CardTier | None = None) -> dict:
    row, user = await setup(db, code, lock=True)
    if row.card_id:
        return method(await db.get_one(DLocalSavedCard, row.card_id))
    await db.get_one(User, user.id, with_for_update=True)
    result = await gateway.request("POST", "/v1/cards", data.model_dump(mode="json"),
                                   reject_code="CARD_SETUP_REJECTED")
    token = result.get("card_token")
    last4 = result.get("last4")
    brand, _ = BRANDS.get(result.get("brand"), ("card", "Tarjeta"))
    try:
        month = int(result["expiration_month"])
        year = int(result["expiration_year"])
    except (KeyError, ValueError, TypeError):
        raise unavailable() from None
    if (not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{12,256}", token)
        or not isinstance(last4, str) or not re.fullmatch(r"[0-9]{4}", last4)
        or not 1 <= month <= 12 or not now().year <= year <= now().year + 30):
        raise unavailable()
    token_digest = digest(token)
    card = await db.scalar(select(DLocalSavedCard).where(DLocalSavedCard.token_digest == token_digest))
    if card and card.customer_id != user.id:
        raise HTTPException(409, detail={"code": "CARD_SETUP_REJECTED"})
    if card is None:
        card = DLocalSavedCard(customer_id=user.id, encrypted_token=encryption().encrypt(token.encode()).decode(),
                              token_digest=token_digest, brand=brand, last4=last4, expiry_month=month,
                              expiry_year=year, created_at=now())
        db.add(card)
        await db.flush()
    card.holder_name = " ".join(f"{data.cardholder_first_name} {data.cardholder_last_name}".split())
    if issuer and card.issuer is None:
        card.issuer = issuer
    if issuer == card.issuer == "banreservas" and card_tier == "gold" and card.brand in {"visa", "mastercard"}:
        card.card_tier = card_tier
    row.card_id = card.id
    return method(card)
