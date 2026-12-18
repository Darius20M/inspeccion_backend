import re
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from math import ceil
from urllib.parse import urlencode, urlsplit
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import now
from app.integrations.payments import dlocal_go_sandbox as gateway
from app.modules.checkout.models.checkout import Checkout, CheckoutQuote
from app.modules.checkout.services import scheduled_payment
from app.modules.payments.models.payment import (
    DLocalAbandonedOrder, DLocalGoSandboxOrder, DLocalSavedCardAttempt, Payment, PayPalSandboxOrder,
)
from app.modules.payments.services import hosted_checkout, paypal_sandbox

METHOD = "dlocal_go_sandbox"
ROUTE = "/api/v1/payment/dlocal-go-sandbox"


def public_origin() -> str | None:
    return hosted_checkout.valid_origin(get_settings().dlocal_go_sandbox_public_origin)


def configured() -> bool:
    return bool(gateway.credentials() and public_origin())


def app_return_url(client: hosted_checkout.HostedClient) -> str | None:
    return hosted_checkout.app_return_url(client, get_settings().dlocal_go_sandbox_web_origin)


def available(quote: CheckoutQuote) -> bool:
    return configured() and quote.price["currency"] == "DOP"


def amount(value: object) -> int | None:
    try:
        units = Decimal(str(value)) * 100
        if units.is_finite() and units == units.to_integral_value():
            return int(units)
    except InvalidOperation:
        pass
    return None


def gateway_id(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,80}", value):
        raise gateway.unavailable()
    return value


def approval_url(value: object) -> str:
    if isinstance(value, str) and len(value) <= 512:
        try:
            url = urlsplit(value)
        except ValueError:
            raise gateway.unavailable() from None
        if url.scheme == "https" and url.netloc == "checkout-sbx.dlocalgo.com":
            return value
    raise gateway.unavailable()


async def require_idle(db: AsyncSession, quote: CheckoutQuote, *, resume: bool = False) -> None:
    unfinished = select(DLocalGoSandboxOrder.quote_id).join(
        CheckoutQuote, CheckoutQuote.id == DLocalGoSandboxOrder.quote_id,
    ).where(CheckoutQuote.customer_id == quote.customer_id, DLocalGoSandboxOrder.release_due_at.is_not(None),
            ~exists().where(Payment.checkout_id == CheckoutQuote.id))
    if resume:
        unfinished = unfinished.where(DLocalGoSandboxOrder.quote_id != quote.id)
    if await db.scalar(unfinished.limit(1)):
        raise HTTPException(409, detail={"code": "PAYMENT_ATTEMPT_PENDING"})
    creating = select(DLocalSavedCardAttempt.quote_id).join(CheckoutQuote).where(
        CheckoutQuote.customer_id == quote.customer_id, CheckoutQuote.expires_at > now(),
        ~exists().where(DLocalGoSandboxOrder.quote_id == CheckoutQuote.id),
    )
    if resume:
        creating = creating.where(DLocalSavedCardAttempt.quote_id != quote.id)
    if await db.scalar(creating.limit(1)):
        raise HTTPException(409, detail={"code": "PAYMENT_ATTEMPT_PENDING"})


async def require_no_paypal_hold(db: AsyncSession, quote: CheckoutQuote) -> None:
    pending = await db.scalars(select(PayPalSandboxOrder).join(
        CheckoutQuote, CheckoutQuote.id == PayPalSandboxOrder.quote_id,
    ).where(CheckoutQuote.customer_id == quote.customer_id, PayPalSandboxOrder.release_due_at.is_not(None),
            ~exists().where(Payment.checkout_id == CheckoutQuote.id)))
    for order in pending:
        authorization = paypal_sandbox.order_authorization(await paypal_sandbox.read_order(order), order)
        if authorization and authorization.get("status") not in {"VOIDED", "EXPIRED", "DENIED"}:
            raise HTTPException(409, detail={"code": "PAYMENT_ATTEMPT_PENDING"})


async def start(db: AsyncSession, quote: CheckoutQuote, client: hosted_checkout.HostedClient) -> DLocalGoSandboxOrder:
    origin = public_origin()
    if not origin or not available(quote) or not app_return_url(client):
        raise gateway.unavailable()
    expiry = (quote.expires_at - now()).total_seconds()
    if expiry <= 0:
        raise HTTPException(409, detail={"code": "CHECKOUT_QUOTE_EXPIRED"})
    checkout = await db.get(Checkout, quote.id)
    if checkout and checkout.status != scheduled_payment.STATUS:
        raise HTTPException(409, detail={"code": "CHECKOUT_QUOTE_USED"})
    if not scheduled_payment.can_start(quote, checkout):
        raise HTTPException(409, detail={"code": "SCHEDULE_PAYMENT_WINDOW_CLOSED"})
    await require_idle(db, quote, resume=True)
    if await db.get(DLocalSavedCardAttempt, quote.id):
        raise HTTPException(409, detail={"code": "PAYMENT_ATTEMPT_PENDING"})
    existing = await db.get(DLocalGoSandboxOrder, quote.id)
    if existing:
        if existing.cancel_requested_at:
            raise HTTPException(409, detail={"code": "PAYMENT_CANCELLATION_PENDING"})
        return existing
    await require_no_paypal_hold(db, quote)
    reference = f"chequeao-{quote.id}-{uuid4().hex}"
    payload = checkout_payload(quote, client, origin, reference=reference)
    result = await gateway.request("POST", "/v1/payments", payload)
    total = quote.price["total_minor"]
    if result.get("currency") != "DOP" or amount(result.get("amount")) != total:
        raise gateway.unavailable()
    order = DLocalGoSandboxOrder(
        quote_id=quote.id, order_id=gateway_id(result.get("id")), approval_url=approval_url(result.get("redirect_url")),
        amount_minor=total, release_due_at=quote.expires_at, merchant_reference=reference,
    )
    db.add(order)
    return order


def checkout_payload(quote: CheckoutQuote, client: hosted_checkout.HostedClient, origin: str,
                     *, reference: str | None = None) -> dict:
    total = quote.price["total_minor"]
    expiry = max(1, ceil((quote.expires_at - now()).total_seconds() / 60))
    parameters = {"client": client, "checkout_id": str(quote.id)}
    if reference:
        parameters["attempt"] = reference
    callback = origin + ROUTE + "/return?" + urlencode(parameters)
    payload = {
        "amount": total / 100, "country": "DO", "currency": "DOP", "capture": False,
        "payment_type": "CREDIT_CARD", "order_id": reference or f"chequeao-{quote.id}", "description": "CHEQUEALO · evaluación de prueba",
        "success_url": callback, "back_url": callback + "&cancelled=true",
        "expiration_type": "MINUTES", "expiration_value": expiry,
    }
    if origin.startswith("https://"):
        payload["notification_url"] = origin + ROUTE + "/webhook"
    return payload


async def read(order: DLocalGoSandboxOrder | DLocalAbandonedOrder) -> dict:
    payload = await gateway.request("GET", f"/v1/payments/{gateway_id(order.order_id)}")
    if (payload.get("id") != order.order_id or payload.get("order_id") != (order.merchant_reference or f"chequeao-{order.quote_id}")
        or payload.get("country") != "DO" or payload.get("currency") != "DOP"
        or amount(payload.get("amount")) != order.amount_minor):
        raise gateway.unavailable()
    return payload


def held(payload: dict, order: DLocalGoSandboxOrder | DLocalAbandonedOrder) -> bool:
    # dLocal Go uses PENDING for an approved authorization. The amount is only present after approval.
    return (payload.get("status") in {"PENDING", "AUTHORIZED"} and payload.get("status_detail") != "PAYMENT_FAILED"
            and amount(payload.get("authorized_amount")) == order.amount_minor and not payload.get("captured_amount"))


async def authorize(db: AsyncSession, quote: CheckoutQuote) -> None:
    order = await db.get(DLocalGoSandboxOrder, quote.id, with_for_update=True)
    if order is not None and order.cancel_requested_at:
        raise HTTPException(409, detail={"code": "PAYMENT_CANCELLATION_PENDING"})
    if order is None or not held(await read(order), order):
        raise HTTPException(409, detail={"code": "DLOCAL_GO_APPROVAL_REQUIRED"})
    order.release_due_at = None


async def capture(order: DLocalGoSandboxOrder, amount_minor: int) -> None:
    payload = await read(order)
    if held(payload, order):
        try:
            await gateway.request("POST", f"/v1/payments/{order.order_id}/capture", {"amount": amount_minor / 100})
        except HTTPException:
            # A response can be lost after a successful capture. Read before making another attempt.
            pass
        payload = await read(order)
    if payload.get("status") != "PAID" or amount(payload.get("captured_amount")) != amount_minor:
        raise HTTPException(409, detail={"code": "DLOCAL_GO_CAPTURE_UNCONFIRMED"})


async def release(order: DLocalGoSandboxOrder, fee: int = 0) -> bool:
    if fee:
        await capture(order, fee)
        return True
    return await release_hold(order, await read(order))


async def release_hold(order: DLocalGoSandboxOrder | DLocalAbandonedOrder, payload: dict) -> bool:
    if held(payload, order):
        try:
            await gateway.request("POST", f"/v1/payments/{order.order_id}/cancel", {})
        except HTTPException:
            pass
        payload = await read(order)
    return payload.get("status") in {"CANCELLED", "EXPIRED", "REJECTED"} and not payload.get("captured_amount")


async def reschedule_release(order: DLocalGoSandboxOrder, payment_exists: bool) -> None:
    released = await release(order, order.release_fee_minor or 0)
    if not released and payment_exists:
        raise HTTPException(409, detail={"code": "DLOCAL_GO_RELEASE_UNCONFIRMED"})
    order.release_due_at = None if released else now() + timedelta(seconds=45)


async def cancel_pending(db: AsyncSession, order: DLocalGoSandboxOrder) -> bool:
    order.cancel_requested_at = order.cancel_requested_at or now()
    try:
        payload = await read(order)
        if unstarted(payload):
            # The hosted form is still open at dLocal Go. Keep its reference for late authorization releases.
            db.add(DLocalAbandonedOrder(order_id=order.order_id, quote_id=order.quote_id,
                                       amount_minor=order.amount_minor, merchant_reference=order.merchant_reference,
                                       reconcile_at=now(), expires_at=now() + timedelta(hours=25)))
        elif not await release_hold(order, payload):
            order.release_due_at = now() + timedelta(seconds=45)
            return False
    except HTTPException:
        order.release_due_at = now() + timedelta(seconds=45)
        return False
    await db.delete(order)
    return True


def unstarted(payload: dict) -> bool:
    return (payload.get("status") == "PENDING" and payload.get("status_detail") == "CREATED"
            and not payload.get("authorized_amount") and not payload.get("captured_amount"))


async def reconcile_abandoned(db: AsyncSession) -> None:
    if not gateway.credentials():
        return
    timestamp = now()
    order = await db.scalar(select(DLocalAbandonedOrder).where(DLocalAbandonedOrder.reconcile_at <= timestamp)
                            .order_by(DLocalAbandonedOrder.reconcile_at).limit(1).with_for_update(skip_locked=True))
    if order is None:
        return
    try:
        payload = await read(order)
        if await release_hold(order, payload) or (timestamp >= order.expires_at and unstarted(payload)):
            order.reconcile_at = None
            return
    except HTTPException:
        pass
    order.reconcile_at = timestamp + timedelta(minutes=5)
