import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import now
from app.integrations.payments import paypal_sandbox as gateway
from app.modules.checkout.models.checkout import Checkout, CheckoutQuote
from app.modules.checkout.services import scheduled_payment
from app.modules.payments.models.payment import PayPalSandboxOrder
from app.modules.payments.services import hosted_checkout

METHOD = "paypal_sandbox"
RETURN_PATH = "/api/v1/payment/paypal-sandbox/return"


def usd_minor(amount: int, rate: Decimal) -> int:
    return int((Decimal(amount) / rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def amount_json(minor: int) -> dict:
    return {"currency_code": "USD", "value": f"{Decimal(minor) / 100:.2f}"}


def matches_amount(amount: dict, minor: int) -> bool:
    try:
        return amount["currency_code"] == "USD" and Decimal(amount["value"]) == Decimal(minor) / 100
    except (InvalidOperation, KeyError, TypeError):
        return False


def return_url() -> str | None:
    origin = hosted_checkout.valid_origin(get_settings().paypal_sandbox_public_origin)
    return origin + RETURN_PATH if origin and gateway.configured() else None


def app_return_url(client: hosted_checkout.HostedClient) -> str | None:
    return hosted_checkout.app_return_url(client, get_settings().paypal_sandbox_web_origin)


def available(quote: CheckoutQuote) -> bool:
    rate = get_settings().paypal_sandbox_dop_per_usd
    return bool(return_url() and rate and quote.price["currency"] == "DOP"
                and usd_minor(quote.price["total_minor"], rate) > 0)


def gateway_id(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,64}", value):
        raise gateway.unavailable()
    return value


def approval_url(links: list[dict]) -> str:
    for link in links:
        if link.get("rel") in {"approve", "payer-action"}:
            value = link.get("href", "")
            try:
                url = urlsplit(value)
                if (len(value) <= 512 and url.scheme == "https"
                    and url.netloc in {"www.sandbox.paypal.com", "sandbox.paypal.com"}):
                    return value
            except ValueError:
                continue
    raise gateway.unavailable()


async def start(db: AsyncSession, quote: CheckoutQuote, client: hosted_checkout.HostedClient = "web") -> PayPalSandboxOrder:
    target = return_url()
    if not available(quote) or not target:
        raise gateway.unavailable()
    if quote.expires_at <= now():
        raise HTTPException(409, detail={"code": "CHECKOUT_QUOTE_EXPIRED"})
    checkout = await db.get(Checkout, quote.id)
    if checkout and checkout.status != scheduled_payment.STATUS:
        raise HTTPException(409, detail={"code": "CHECKOUT_QUOTE_USED"})
    if not scheduled_payment.can_start(quote, checkout):
        raise HTTPException(409, detail={"code": "SCHEDULE_PAYMENT_WINDOW_CLOSED"})
    order = await db.get(PayPalSandboxOrder, quote.id)
    if order is not None:
        return order
    rate = get_settings().paypal_sandbox_dop_per_usd
    minor = usd_minor(quote.price["total_minor"], rate)
    callback = f"{target}?client={client}"
    result = await gateway.request("POST", "/v2/checkout/orders", quote_id=quote.id, operation="create", payload={
        "intent": "AUTHORIZE",
        "purchase_units": [{"reference_id": str(quote.id), "amount": amount_json(minor)}],
        "payment_source": {"paypal": {"experience_context": {
            "return_url": callback, "cancel_url": f"{callback}&cancelled=true",
            "user_action": "CONTINUE", "shipping_preference": "NO_SHIPPING",
        }}},
    })
    order = PayPalSandboxOrder(
        quote_id=quote.id, order_id=gateway_id(result.get("id")), approval_url=approval_url(result.get("links", [])),
        usd_minor=minor, dop_per_usd=rate, release_due_at=quote.expires_at,
    )
    db.add(order)
    return order


def order_authorization(response: dict, order: PayPalSandboxOrder) -> dict | None:
    units = response.get("purchase_units", [])
    if (response.get("id") != order.order_id or len(units) != 1
        or units[0].get("reference_id") != str(order.quote_id)):
        raise gateway.unavailable()
    holds = units[0].get("payments", {}).get("authorizations", [])
    if not holds:
        return None
    if len(holds) != 1 or not matches_amount(holds[0].get("amount"), order.usd_minor):
        raise gateway.unavailable()
    return holds[0]


async def read_order(order: PayPalSandboxOrder) -> dict:
    return await gateway.request("GET", f"/v2/checkout/orders/{gateway_id(order.order_id)}")


async def authorize(db: AsyncSession, quote: CheckoutQuote) -> None:
    if not gateway.configured():
        raise gateway.unavailable()
    order = await db.get(PayPalSandboxOrder, quote.id, with_for_update=True)
    if order is None:
        raise HTTPException(409, detail={"code": "PAYPAL_APPROVAL_REQUIRED"})
    response = await read_order(order)
    hold = order_authorization(response, order)
    if hold is None:
        if response.get("status") != "APPROVED":
            raise HTTPException(409, detail={"code": "PAYPAL_APPROVAL_REQUIRED"})
        response = await gateway.request("POST", f"/v2/checkout/orders/{gateway_id(order.order_id)}/authorize",
                                         quote_id=quote.id, operation="authorize", payload={})
        hold = order_authorization(response, order)
    if not hold:
        raise gateway.unavailable()
    authorization_id = gateway_id(hold.get("id"))
    if hold.get("status") == "PENDING":
        hold = await gateway.request("GET", f"/v2/payments/authorizations/{authorization_id}")
    if hold.get("status") != "CREATED" or hold.get("id") != authorization_id or not matches_amount(
        hold.get("amount"), order.usd_minor,
    ):
        raise HTTPException(409, detail={"code": "PAYPAL_AUTHORIZATION_UNCONFIRMED"})
    order.authorization_id = authorization_id
    order.release_due_at = None


async def capture(order: PayPalSandboxOrder, amount: int) -> None:
    minor = min(order.usd_minor, usd_minor(amount, order.dop_per_usd))
    if minor <= 0:
        raise gateway.unavailable()
    auth_id = gateway_id(order.authorization_id)
    try:
        result = await gateway.request("POST", f"/v2/payments/authorizations/{auth_id}/capture",
                                       quote_id=order.quote_id, operation="capture",
                                       payload={"amount": amount_json(minor), "final_capture": True})
    except HTTPException:
        response = await read_order(order)
        hold = order_authorization(response, order)
        captures = response["purchase_units"][0].get("payments", {}).get("captures", [])
        if not hold or hold.get("id") != auth_id or len(captures) != 1:
            raise
        result = captures[0]
    capture_id = gateway_id(result.get("id"))
    if result.get("status") == "PENDING":
        result = await gateway.request("GET", f"/v2/payments/captures/{capture_id}")
    if result.get("status") != "COMPLETED" or result.get("id") != capture_id or not matches_amount(result.get("amount"), minor):
        raise HTTPException(409, detail={"code": "PAYPAL_CAPTURE_UNCONFIRMED"})
    order.capture_id = capture_id


async def refund(order: PayPalSandboxOrder, reason: str | None = None) -> None:
    """Return the whole capture. PayPal repeats the same answer when the request id was already used."""
    capture_id = gateway_id(order.capture_id)
    payload = {"note_to_payer": reason[:250]} if reason else {}
    try:
        result = await gateway.request("POST", f"/v2/payments/captures/{capture_id}/refund",
                                       quote_id=order.quote_id, operation="refund", payload=payload)
        confirmed = result.get("status") in {"COMPLETED", "PENDING"}
    except HTTPException:
        # The answer may have been lost after the money was already returned.
        result = await gateway.request("GET", f"/v2/payments/captures/{capture_id}")
        confirmed = result.get("id") == capture_id and result.get("status") == "REFUNDED"
    if not confirmed:
        raise HTTPException(409, detail={"code": "PAYPAL_REFUND_UNCONFIRMED"})


async def void(quote_id: UUID, authorization_id: str) -> None:
    auth_id = gateway_id(authorization_id)
    path = f"/v2/payments/authorizations/{auth_id}"
    try:
        await gateway.request("POST", f"{path}/void", quote_id=quote_id, operation="void")
    except HTTPException:
        hold = await gateway.request("GET", path)
        if hold.get("id") != auth_id or hold.get("status") not in {"VOIDED", "EXPIRED", "DENIED"}:
            raise


async def void_orphan(order: PayPalSandboxOrder) -> None:
    hold = order_authorization(await read_order(order), order)
    if hold and hold.get("status") in {"CREATED", "PENDING"}:
        await void(order.quote_id, gateway_id(hold.get("id")))
