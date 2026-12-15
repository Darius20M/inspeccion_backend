from datetime import timedelta
from urllib.parse import urlencode
from uuid import UUID

from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.integrations.payments import dlocal_go_sandbox as gateway
from app.modules.checkout.models.checkout import Checkout, CheckoutQuote
from app.modules.checkout.services import scheduled_payment
from app.modules.payments.models.payment import DLocalGoSandboxOrder, DLocalSavedCard, DLocalSavedCardAttempt
from app.modules.payments.services import dlocal_cards, dlocal_go_sandbox as dlocal, hosted_checkout, routing
from app.modules.users.models.user import User


async def start(db: AsyncSession, quote: CheckoutQuote, customer: User, card_id: UUID,
                client: hosted_checkout.HostedClient) -> tuple[DLocalGoSandboxOrder, bool]:
    origin = dlocal.public_origin()
    if not origin or not dlocal_cards.configured() or not dlocal.available(quote) or not dlocal.app_return_url(client):
        raise dlocal_cards.unavailable()
    card = await db.get(DLocalSavedCard, card_id)
    if card is None or card.customer_id != customer.id or not dlocal_cards.usable(card):
        raise HTTPException(404, detail={"code": "PAYMENT_METHOD_NOT_FOUND"})
    checkout = await db.get(Checkout, quote.id)
    if checkout and checkout.status != scheduled_payment.STATUS:
        raise HTTPException(409, detail={"code": "CHECKOUT_QUOTE_USED"})
    if quote.expires_at <= now():
        raise HTTPException(409, detail={"code": "CHECKOUT_QUOTE_EXPIRED"})
    if not scheduled_payment.can_start(quote, checkout):
        raise HTTPException(409, detail={"code": "SCHEDULE_PAYMENT_WINDOW_CLOSED"})
    pending = await db.get(DLocalSavedCardAttempt, quote.id)
    order = await db.get(DLocalGoSandboxOrder, quote.id)
    if (pending and pending.card_id != card.id) or (order and pending is None):
        raise HTTPException(409, detail={"code": "PAYMENT_ATTEMPT_PENDING"})
    if order:
        return await verify(db, pending, order, await dlocal.read(order))
    await dlocal.require_idle(db, quote, resume=True)
    if pending:
        result = await find_payment(quote.id, pending, customer.email)
        if result is None:
            raise HTTPException(409, detail={"code": "PAYMENT_ATTEMPT_PENDING"})
    else:
        await routing.require_new_provider(db, dlocal.METHOD)
        await dlocal.require_no_paypal_hold(db, quote)
        try:
            token = dlocal_cards.encryption().decrypt(card.encrypted_token.encode()).decode()
        except InvalidToken:
            raise dlocal_cards.unavailable() from None
        pending = DLocalSavedCardAttempt(quote_id=quote.id, card_id=card.id, created_at=now(), reconcile_at=quote.expires_at)
        db.add(pending)
        # Persist the intent before contacting the gateway. A lost response must never send another authorization.
        await db.commit()
        await db.get_one(CheckoutQuote, quote.id, with_for_update=True)
        payload = dlocal.checkout_payload(quote, client, origin)
        payload.update(card_token=token, payer={"email": customer.email}, allow_3ds=True)
        try:
            result = await gateway.request("POST", "/v1/payments", payload, reject_code="SAVED_CARD_DECLINED")
        except HTTPException as error:
            if error.status_code == 422:
                await db.delete(pending)
                await db.commit()
            raise
    order = provider_order(quote, result)
    is_held = dlocal.held(result, order)
    if not is_held and result.get("redirect_url"):
        order.approval_url = dlocal.approval_url(result["redirect_url"])
    return await verify(db, pending, order, result)


def provider_order(quote: CheckoutQuote, result: dict) -> DLocalGoSandboxOrder:
    if (result.get("order_id") != f"chequeao-{quote.id}" or result.get("country") != "DO"
        or result.get("currency") != "DOP" or dlocal.amount(result.get("amount")) != quote.price["total_minor"]):
        raise gateway.unavailable()
    return DLocalGoSandboxOrder(quote_id=quote.id, order_id=dlocal.gateway_id(result.get("id")), approval_url="",
                               amount_minor=quote.price["total_minor"], release_due_at=quote.expires_at)


async def verify(db: AsyncSession, pending: DLocalSavedCardAttempt, order: DLocalGoSandboxOrder,
                 result: dict) -> tuple[DLocalGoSandboxOrder, bool]:
    if result.get("status") in {"CANCELLED", "EXPIRED", "REJECTED"} and not result.get("captured_amount"):
        if order in db:
            await db.delete(order)
        await db.delete(pending)
        await db.commit()
        raise HTTPException(422, detail={"code": "SAVED_CARD_DECLINED"})
    db.add(order)
    pending.reconcile_at = None
    return order, dlocal.held(result, order)


async def find_payment(quote_id: UUID, attempt: DLocalSavedCardAttempt, email: str) -> dict | None:
    args = urlencode({"country": "DO", "client_email": email,
                      "start_date": (attempt.created_at - timedelta(days=1)).date().isoformat(),
                      "end_date": (now() + timedelta(days=1)).date().isoformat()})
    response = await gateway.request("GET", f"/v1/payments?{args}")
    matches = [item for item in response.get("data", []) if isinstance(item, dict)
               and item.get("order_id") == f"chequeao-{quote_id}"]
    if len(matches) > 1:
        raise gateway.unavailable()
    return matches[0] if matches else None


async def reconcile_expired_attempt(db: AsyncSession) -> None:
    if not gateway.credentials():
        return
    quote_id = await db.scalar(select(DLocalSavedCardAttempt.quote_id).where(
        DLocalSavedCardAttempt.reconcile_at <= now(),
        ~exists().where(DLocalGoSandboxOrder.quote_id == DLocalSavedCardAttempt.quote_id),
    ).order_by(DLocalSavedCardAttempt.reconcile_at).limit(1))
    if quote_id is None:
        return
    quote = await db.get(CheckoutQuote, quote_id, with_for_update={"skip_locked": True})
    attempt = await db.get(DLocalSavedCardAttempt, quote_id, with_for_update=True) if quote else None
    if not attempt or not attempt.reconcile_at or await db.get(DLocalGoSandboxOrder, quote_id):
        return
    customer = await db.get_one(User, quote.customer_id)
    try:
        result = await find_payment(quote.id, attempt, customer.email)
        if result:
            db.add(provider_order(quote, result))
            attempt.reconcile_at = None
            return
    except HTTPException:
        pass
    attempt.reconcile_at = now() + timedelta(minutes=5)
