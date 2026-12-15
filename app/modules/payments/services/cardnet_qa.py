from base64 import urlsafe_b64encode
from datetime import timedelta
from hmac import digest
from secrets import randbelow
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import now, secret
from app.integrations.payments import cardnet_qa
from app.modules.checkout.models.checkout import Checkout, CheckoutQuote
from app.modules.payments.models.payment import CardnetQAAttempt

ROUTE = "/api/v1/payment/cardnet-qa"
SESSION_LIFETIME = timedelta(minutes=25)
CHECK_INTERVAL = timedelta(seconds=3)


def public_origin() -> str | None:
    settings = get_settings()
    if settings.app_env == "prod" or not settings.cardnet_qa_enabled or not settings.cardnet_qa_public_origin:
        return None
    address = urlsplit(str(settings.cardnet_qa_public_origin))
    if address.username or address.password or address.path not in ("", "/") or address.query or address.fragment:
        return None
    if address.scheme != "https" and not (
        settings.app_env == "dev" and address.hostname in {"localhost", "127.0.0.1", "::1"}
    ):
        return None
    return f"{address.scheme}://{address.netloc}"


def available(quote: CheckoutQuote) -> bool:
    return (
        quote.timing == "now" and quote.channel == "automatic"
        and quote.price["currency"] == "DOP" and 0 < quote.price["total_minor"] < 10**12
        and public_origin() is not None
    )


def unavailable() -> HTTPException:
    return HTTPException(503, detail={"code": "CARDNET_QA_UNAVAILABLE"})


def vault() -> Fernet:
    return Fernet(urlsafe_b64encode(digest(secret("jwt_secret").encode(), b"chequeao cardnet qa sessions v1", "sha256")))


async def find_attempt(db: AsyncSession, quote_id: UUID, *, lock: bool = False) -> CardnetQAAttempt | None:
    query = select(CardnetQAAttempt).where(CardnetQAAttempt.quote_id == quote_id)
    return await db.scalar(query.with_for_update() if lock else query)


def is_open(attempt: CardnetQAAttempt) -> bool:
    return attempt.status == "pending" and attempt.created_at + SESSION_LIFETIME > now()


async def expire_sessions(db: AsyncSession) -> None:
    if public_origin() is None:
        return
    await db.execute(update(CardnetQAAttempt).where(
        CardnetQAAttempt.status == "pending",
        CardnetQAAttempt.created_at <= now() - SESSION_LIFETIME,
    ).values(status="unverified", encrypted_session_key=None))


async def create_attempt(db: AsyncSession, quote: CheckoutQuote) -> CardnetQAAttempt:
    origin = public_origin()
    if origin is None or not available(quote):
        raise unavailable()
    existing = await find_attempt(db, quote.id)
    if existing is not None:
        return existing
    timestamp = now()
    if quote.expires_at <= timestamp:
        raise HTTPException(409, detail={"code": "CHECKOUT_QUOTE_EXPIRED"})
    if await db.get(Checkout, quote.id) is not None:
        raise HTTPException(409, detail={"code": "CARDNET_QA_QUOTE_USED"})
    cipher = vault()
    identifier = uuid4()
    transaction = f"{randbelow(900_000) + 100_000}"
    try:
        session = await cardnet_qa.open_session(
            get_settings(), order=identifier.hex, transaction=transaction, total_minor=quote.price["total_minor"],
            tax_minor=quote.price["tax_minor"], return_url=f"{origin}{ROUTE}/return",
        )
    except cardnet_qa.CardnetUnavailable:
        raise unavailable() from None
    attempt = CardnetQAAttempt(
        id=identifier, quote_id=quote.id, status="pending", session_id=session.id,
        encrypted_session_key=cipher.encrypt(session.key.encode()).decode(),
        transaction_number=transaction, created_at=timestamp,
    )
    db.add(attempt)
    await db.flush()
    return attempt


async def verify(attempt: CardnetQAAttempt) -> None:
    if attempt.status != "pending":
        return
    timestamp = now()
    if not is_open(attempt) or not attempt.encrypted_session_key:
        attempt.status = "unverified"
        attempt.encrypted_session_key = None
        return
    if attempt.checked_at and timestamp - attempt.checked_at < CHECK_INTERVAL:
        return
    try:
        key = vault().decrypt(attempt.encrypted_session_key.encode()).decode()
        result = await cardnet_qa.authorization(
            cardnet_qa.HostedSession(attempt.session_id, key), order=attempt.id.hex,
            transaction=attempt.transaction_number,
        )
    except (InvalidToken, cardnet_qa.CardnetUnavailable):
        raise unavailable() from None
    attempt.checked_at = timestamp
    attempt.status = result.status
    attempt.response_code = result.code
    if result.status != "pending":
        attempt.encrypted_session_key = None
