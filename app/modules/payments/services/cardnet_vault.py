import re
from uuid import UUID

from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import cipher, now
from app.integrations.payments import cardnet_vault as gateway
from app.integrations.payments.cardnet_qa import CardnetUnavailable
from app.modules.payments.models.payment import CardnetQAAccount, CardnetQACard
from app.modules.payments.services.cardnet_qa import public_origin
from app.modules.users.models.user import User

BRANDS = {"visa": "Visa", "mastercard": "Mastercard", "americanexpress": "American Express", "amex": "American Express"}
CARD_TOKEN = re.compile(r"CT_[A-Za-z0-9_-]{12,150}\Z")
EXPIRY = re.compile(r"[0-9]{4}(?:0[1-9]|1[0-2])\Z")
LAST4 = re.compile(r"[0-9]{4}\Z")


def enabled() -> bool:
    settings = get_settings()
    return bool(public_origin() and settings.cardnet_qa_vault_public_key and settings.cardnet_qa_vault_private_key
                and settings.cardnet_qa_vault_encryption_key)


def unavailable() -> HTTPException:
    return HTTPException(503, detail={"code": "CARDNET_VAULT_UNAVAILABLE"})


def encryption():
    return cipher("cardnet_qa_vault_encryption_key")


async def account_for_update(db: AsyncSession, user_id: UUID) -> CardnetQAAccount | None:
    if not enabled():
        raise unavailable()
    await db.get_one(User, user_id, with_for_update=True)
    return await db.get(CardnetQAAccount, user_id)


def usable(card: CardnetQACard) -> bool:
    today = now()
    return card.enabled and (card.expiry_year, card.expiry_month) >= (today.year, today.month)


async def saved_cards(db: AsyncSession, user_id: UUID) -> list[CardnetQACard]:
    return list(await db.scalars(select(CardnetQACard).where(CardnetQACard.customer_id == user_id)
                                 .order_by(CardnetQACard.gateway_profile_id)))


async def wallet(db: AsyncSession, user_id: UUID) -> dict:
    if not enabled():
        return {"available": False, "cards": []}
    account = await db.get(CardnetQAAccount, user_id)
    if not account:
        return {"available": True, "cards": []}
    rows = await saved_cards(db, user_id)
    return {"available": True, "cards": [
        {
            "id": card.id, "brand": card.brand, "last4": card.last4, "expiry_month": card.expiry_month,
            "expiry_year": card.expiry_year, "is_default": usable(card) and card.gateway_profile_id == account.default_profile_id,
            "status": "pending" if not card.enabled else "active" if usable(card) else "expired",
        }
        for card in rows
    ]}


def checked_customer(data: dict, user_id: UUID, expected_id: int | None = None) -> int:
    identifier = data.get("CustomerId")
    if (type(identifier) is not int or not 0 < identifier < 2**63 or data.get("CommerceCustomerId") != str(user_id)
            or (expected_id is not None and expected_id != identifier)):
        raise CardnetUnavailable
    return identifier


async def start(db: AsyncSession, user_id: UUID) -> str:
    account = await account_for_update(db, user_id)
    encryption()
    try:
        if account is None:
            data = await gateway.customer(payload={
                "CommerceCustomerId": str(user_id), "Email": f"chequeao-qa-{user_id.hex}@example.invalid",
            })
            customer_id = checked_customer(data, user_id)
            account = CardnetQAAccount(customer_id=user_id, gateway_customer_id=customer_id)
            db.add(account)
            # Preserve the assigned customer even if requesting the hosted session fails.
            await db.commit()
        data = await gateway.customer(f"/{account.gateway_customer_id}")
        checked_customer(data, user_id, account.gateway_customer_id)
        return gateway.capture_url(data)
    except CardnetUnavailable:
        raise unavailable() from None


def profile_data(raw: dict) -> tuple[int, dict] | None:
    brand = BRANDS.get(re.sub(r"[^a-z]", "", str(raw.get("Brand", "")).lower()))
    if not brand:
        return None
    reference, token, expiry, ending, active = (
        raw.get("PaymentProfileId"), raw.get("Token"), raw.get("Expiration"), raw.get("Last4"), raw.get("Enabled"),
    )
    if type(ending) is int and 0 <= ending < 10_000:
        ending = f"{ending:04d}"
    if (type(reference) is not int or not 0 < reference < 2**63 or not isinstance(token, str) or not CARD_TOKEN.fullmatch(token)
            or not isinstance(expiry, str) or not EXPIRY.fullmatch(expiry) or not isinstance(ending, str)
            or not LAST4.fullmatch(ending) or type(active) is not bool):
        raise CardnetUnavailable
    return reference, {
        "encrypted_token": encryption().encrypt(token.encode()).decode(), "brand": brand, "last4": ending,
        "expiry_year": int(expiry[:4]), "expiry_month": int(expiry[4:]), "enabled": active,
    }


async def store_profiles(db: AsyncSession, account: CardnetQAAccount, data: dict) -> None:
    checked_customer(data, account.customer_id, account.gateway_customer_id)
    profiles = data.get("PaymentProfiles")
    if "PaymentProfiles" not in data or (profiles is not None and not isinstance(profiles, list)):
        raise CardnetUnavailable
    stored = {card.gateway_profile_id: card for card in await saved_cards(db, account.customer_id)}
    seen = set()
    active = []
    for raw in profiles or []:
        if not isinstance(raw, dict):
            raise CardnetUnavailable
        profile = profile_data(raw)
        if profile is None:
            continue
        reference, fields = profile
        if reference in seen:
            raise CardnetUnavailable
        seen.add(reference)
        card = stored.pop(reference, None)
        if card:
            for key, value in fields.items():
                setattr(card, key, value)
        else:
            card = CardnetQACard(customer_id=account.customer_id, gateway_profile_id=reference, **fields)
            db.add(card)
        if usable(card):
            active.append(reference)
    for card in stored.values():
        await db.delete(card)
    if account.default_profile_id not in active:
        account.default_profile_id = min(active, default=None)
    await db.flush()


async def sync(db: AsyncSession, user_id: UUID) -> dict:
    account = await account_for_update(db, user_id)
    if account:
        try:
            await store_profiles(db, account, await gateway.customer(f"/{account.gateway_customer_id}"))
        except CardnetUnavailable:
            raise unavailable() from None
    return await wallet(db, user_id)


async def owned_card(db: AsyncSession, user_id: UUID, card_id: UUID) -> CardnetQACard:
    card = await db.scalar(select(CardnetQACard).where(CardnetQACard.id == card_id, CardnetQACard.customer_id == user_id))
    if card is None:
        raise HTTPException(404, detail={"code": "PAYMENT_METHOD_NOT_FOUND"})
    return card


async def choose_default(db: AsyncSession, user_id: UUID, card_id: UUID) -> dict:
    account = await account_for_update(db, user_id)
    card = await owned_card(db, user_id, card_id)
    if not usable(card):
        raise HTTPException(409, detail={"code": "CARDNET_CARD_NOT_ACTIVE"})
    account.default_profile_id = card.gateway_profile_id
    return await wallet(db, user_id)


async def activate(db: AsyncSession, user_id: UUID, card_id: UUID, code: str) -> dict:
    account = await account_for_update(db, user_id)
    card = await owned_card(db, user_id, card_id)
    if card.enabled:
        return await wallet(db, user_id)
    try:
        token = encryption().decrypt(card.encrypted_token.encode()).decode()
        updated = await gateway.customer(f"/{account.gateway_customer_id}/activate", {
            "Token": token, "ActivationCode": code,
        }, activating=True)
        await store_profiles(db, account, updated)
    except gateway.ActivationRejected:
        raise HTTPException(409, detail={"code": "CARDNET_CARD_ACTIVATION_FAILED"}) from None
    except (InvalidToken, CardnetUnavailable):
        raise unavailable() from None
    return await wallet(db, user_id)
