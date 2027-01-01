from datetime import UTC, timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import exists, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.integrations.payments import client as simulation
from app.integrations.payments import dlocal_go_sandbox as dlocal_gateway
from app.integrations.payments import paypal_sandbox as paypal_gateway
from app.modules.checkout.models.checkout import Checkout, CheckoutOffer, CheckoutQuote
from app.modules.checkout.repositories.customer_confirmation import accepted_offer
from app.modules.checkout.services import cancellation
from app.modules.ledger.models.entry import PaymentEntry
from app.modules.payments.models.payment import (DLocalGoSandboxOrder, DLocalSavedCard, DLocalSavedCardAttempt,
                                                 ManualTestSettlement, Payment, PayPalSandboxOrder, Settlement)
from app.modules.payments.services.balance import allocated_amount, provider_available, tip_amount
from app.modules.payments.services import paypal_sandbox as paypal
from app.modules.payments.services import dlocal_go_sandbox as dlocal
from app.modules.payments.services.test_cards import resolve_simulator_method, simulated_method_display
from app.modules.platform.settings import payout_criteria
from app.modules.providers.models.provider import Provider
from app.modules.rewards.models.reward import InspectionTip
from app.modules.rewards.services.coupons import reward_inviter
from app.modules.rewards.services.pricing import final_price


def payment_view(payment: Payment) -> dict:
    return {
        "mode": payment.mode, "status": payment.status, "reference": payment.reference,
        "amount_minor": payment.amount_minor, "captured_minor": payment.captured_minor,
        "currency": payment.currency,
        "reconciled_at": payment.reconciled_at.astimezone(UTC) if payment.reconciled_at else None,
    }


def append_entry(
    db: AsyncSession, payment: Payment, kind: str, amount: int, *, processor: int = 0,
    provider: int = 0, platform: int = 0, processing: int = 0, tax: int = 0,
    settlement_id: UUID | None = None,
) -> None:
    db.add(PaymentEntry(
        checkout_id=payment.checkout_id, kind=kind, amount_minor=amount, processor_minor=processor,
        provider_minor=provider, platform_minor=platform, processing_minor=processing, tax_minor=tax,
        settlement_id=settlement_id, created_at=now(),
    ))


async def authorize(db: AsyncSession, checkout: Checkout, method: str, quote: CheckoutQuote) -> Payment:
    mode = method if method in {paypal.METHOD, dlocal.METHOD} else "simulated"
    if method == paypal.METHOD:
        await paypal.authorize(db, quote)
        brand, last4 = "paypal", None
    elif method == dlocal.METHOD:
        await dlocal.authorize(db, quote)
        attempt = await db.get(DLocalSavedCardAttempt, quote.id)
        card = await db.get(DLocalSavedCard, attempt.card_id) if attempt else None
        brand, last4 = (card.brand, card.last4) if card else (None, None)
    else:
        simulation.require_simulator(timing=quote.timing)
        simulation.authorize(await resolve_simulator_method(db, quote.customer_id, method))
        brand, last4 = simulated_method_display(method)
    payment = Payment(
        checkout_id=checkout.id, status="authorized", amount_minor=quote.price["total_minor"],
        currency=quote.price["currency"], captured_minor=0, authorized_at=now(),
        method_brand=brand, method_last4=last4, mode=mode,
    )
    db.add(payment)
    await db.flush()
    append_entry(db, payment, "authorization", payment.amount_minor)
    return payment


async def require_authorization(db: AsyncSession, checkout_id: UUID) -> Payment:
    payment = await db.get(Payment, checkout_id, with_for_update=True)
    if payment is None or payment.status != "authorized":
        raise HTTPException(409, detail={"code": "PAYMENT_AUTHORIZATION_REQUIRED"})
    return payment


async def valid_for_replacement(db: AsyncSession, payment: Payment) -> bool:
    if payment.mode == "simulated":
        return True
    try:
        if payment.mode == dlocal.METHOD:
            dlocal_order = await db.get(DLocalGoSandboxOrder, payment.checkout_id)
            return bool(dlocal_order and not dlocal_order.cancel_requested_at
                        and dlocal.held(await dlocal.read(dlocal_order), dlocal_order))
        order = await db.get(PayPalSandboxOrder, payment.checkout_id)
        if order is None or not order.authorization_id:
            return False
        hold = await paypal_gateway.request("GET", f"/v2/payments/authorizations/{paypal.gateway_id(order.authorization_id)}")
        return hold.get("id") == order.authorization_id and hold.get("status") == "CREATED" and paypal.matches_amount(
            hold.get("amount"), order.usd_minor,
        )
    except HTTPException:
        return False


async def request_checkout(db: AsyncSession, request_id: UUID, *, lock: bool = False) -> Checkout | None:
    query = select(Checkout).where(Checkout.request_id == request_id)
    if lock:
        query = query.with_for_update()
    return await db.scalar(query)


async def request_technician_requirements(db: AsyncSession, request_id: UUID) -> list[str]:
    checkout = await request_checkout(db, request_id)
    if checkout is None:
        return []
    quote = await db.get(CheckoutQuote, checkout.id)
    return quote.details["rules"].get("required_technician_capabilities", [])


async def require_request_authorization(db: AsyncSession, request_id: UUID) -> None:
    checkout = await request_checkout(db, request_id, lock=True)
    if checkout is not None:
        await require_authorization(db, checkout.id)


def validate_authorized_amount(payment: Payment, amount: int, currency: str) -> None:
    if amount > payment.amount_minor or currency != payment.currency:
        raise HTTPException(409, detail={"code": "PAYMENT_AUTHORIZATION_REQUIRED"})


async def mark_assigned(db: AsyncSession, request_id: UUID, provider_id: UUID, amount: int, currency: str) -> Checkout | None:
    checkout = await request_checkout(db, request_id, lock=True)
    if checkout is not None:
        payment = await require_authorization(db, checkout.id)
        quote = await db.get_one(CheckoutQuote, checkout.id)
        validate_authorized_amount(payment, amount - quote.price.get("coupon_minor", 0), currency)
        payment.provider_id = provider_id
        checkout.status = "assigned"
        checkout.next_action_at = None
    return checkout


async def capture_request(db: AsyncSession, request_id: UUID) -> None:
    checkout = await request_checkout(db, request_id, lock=True)
    if checkout is None:
        return
    payment = await require_authorization(db, checkout.id)
    quote = await db.get(CheckoutQuote, checkout.id)
    offer = await db.scalar(accepted_offer(checkout.id))
    price = final_price(quote, offer)
    amount = price["total_minor"]
    validate_authorized_amount(payment, amount, price["currency"])
    if payment.mode == paypal.METHOD:
        order = await db.get_one(PayPalSandboxOrder, checkout.id, with_for_update=True)
        await paypal.capture(order, amount)
    elif payment.mode == dlocal.METHOD:
        dlocal_order = await db.get_one(DLocalGoSandboxOrder, checkout.id, with_for_update=True)
        await dlocal.capture(dlocal_order, amount)
    payment.status = "captured"
    payment.captured_minor = amount
    if payment.mode == "simulated":
        append_entry(
            db, payment, "capture", amount, processor=amount,
            provider=price["provider_net_minor"], platform=price["platform_net_minor"],
            processing=price["processing_minor"], tax=price["tax_minor"],
        )
    else:
        append_entry(db, payment, "capture", amount)
        if payment.provider_id and price["provider_net_minor"] > 0:
            db.add(ManualTestSettlement(
                checkout_id=payment.checkout_id, provider_id=payment.provider_id,
                amount_minor=price["provider_net_minor"], currency=payment.currency, created_at=now(),
            ))
    if amount < payment.amount_minor:
        append_entry(db, payment, "release", payment.amount_minor - amount)
    await reward_inviter(db, quote.customer_id, now())


async def release(db: AsyncSession, payment: Payment, cancellation_fee: int = 0, *, provider_fee: int = 0) -> None:
    if payment.status != "authorized":
        return
    if payment.mode == paypal.METHOD:
        order = await db.get_one(PayPalSandboxOrder, payment.checkout_id, with_for_update=True)
        order.release_due_at = now()
        order.release_fee_minor = cancellation_fee
        return
    if payment.mode == dlocal.METHOD:
        dlocal_order = await db.get_one(DLocalGoSandboxOrder, payment.checkout_id, with_for_update=True)
        dlocal_order.release_due_at = now()
        dlocal_order.release_fee_minor = cancellation_fee
        return
    apply_release(db, payment, cancellation_fee, provider_fee=provider_fee)


def apply_release(db: AsyncSession, payment: Payment, cancellation_fee: int, *, provider_fee: int = 0) -> None:
    if cancellation_fee:
        payment.status = "captured"
        payment.captured_minor = cancellation_fee
        processor_amount = cancellation_fee if payment.mode == "simulated" else 0
        if payment.mode == "simulated":
            append_entry(db, payment, "cancellation_fee", cancellation_fee, processor=processor_amount,
                         provider=provider_fee, platform=processor_amount - provider_fee)
        else:
            append_entry(db, payment, "cancellation_fee", cancellation_fee)
            if payment.provider_id and provider_fee:
                db.add(ManualTestSettlement(checkout_id=payment.checkout_id, provider_id=payment.provider_id,
                                            amount_minor=provider_fee, currency=payment.currency, created_at=now()))
    else:
        payment.status = "released"
    remainder = payment.amount_minor - cancellation_fee
    if remainder:
        append_entry(db, payment, "release", remainder)


async def process_paypal_release(db: AsyncSession) -> None:
    if not paypal_gateway.configured():
        return
    timestamp = now()
    quote_id = await db.scalar(select(PayPalSandboxOrder.quote_id).where(
        PayPalSandboxOrder.release_due_at <= timestamp,
    ).order_by(PayPalSandboxOrder.release_due_at, PayPalSandboxOrder.quote_id).limit(1))
    if quote_id is None or await db.get(CheckoutQuote, quote_id, with_for_update={"skip_locked": True}) is None:
        return
    payment = await db.get(Payment, quote_id, with_for_update=True)
    order = await db.get(PayPalSandboxOrder, quote_id, with_for_update=True)
    if order is None or order.release_due_at is None or order.release_due_at > timestamp:
        return
    try:
        if payment is None or payment.mode != paypal.METHOD:
            await paypal.void_orphan(order)
        elif payment.status == "authorized":
            fee = order.release_fee_minor or 0
            if paypal.usd_minor(fee, order.dop_per_usd):
                await paypal.capture(order, fee)
            else:
                await paypal.void(quote_id, order.authorization_id)
                fee = 0
            apply_release(db, payment, fee, provider_fee=(payment.cancellation_details or {}).get("provider_minor", 0) if fee else 0)
    except HTTPException:
        order.release_due_at = timestamp + timedelta(minutes=2)
        return
    order.release_due_at = None


async def process_dlocal_release(db: AsyncSession) -> None:
    if not dlocal_gateway.credentials():
        return
    timestamp = now()
    quote_id = await db.scalar(select(DLocalGoSandboxOrder.quote_id).where(
        DLocalGoSandboxOrder.release_due_at <= timestamp,
    ).order_by(DLocalGoSandboxOrder.release_due_at, DLocalGoSandboxOrder.quote_id).limit(1))
    if quote_id is None or await db.get(CheckoutQuote, quote_id, with_for_update={"skip_locked": True}) is None:
        return
    payment = await db.get(Payment, quote_id, with_for_update=True)
    order = await db.get(DLocalGoSandboxOrder, quote_id, with_for_update=True)
    if order is None or order.release_due_at is None or order.release_due_at > timestamp:
        return
    try:
        managed = payment is not None and payment.mode == dlocal.METHOD and payment.status == "authorized"
        await dlocal.reschedule_release(order, managed)
        if managed and order.release_due_at is None:
            fee = order.release_fee_minor or 0
            apply_release(db, payment, fee, provider_fee=(payment.cancellation_details or {}).get("provider_minor", 0) if fee else 0)
    except HTTPException:
        order.release_due_at = timestamp + timedelta(minutes=2)


async def payment_for_admin(db: AsyncSession, checkout_id: UUID) -> Payment:
    payment = await db.get(Payment, checkout_id, with_for_update=True)
    if payment is None or payment.mode != "simulated":
        raise HTTPException(404, detail={"code": "PAYMENT_NOT_FOUND"})
    return payment


def refundable(payment: Payment) -> bool:
    # dLocal Go does not document a refund for its payments, so those are returned from its own dashboard.
    return payment.status == "captured" and payment.mode in {"simulated", paypal.METHOD}


async def refund(db: AsyncSession, checkout_id: UUID, *, reason: str | None = None) -> Payment:
    payment = await db.get(Payment, checkout_id, with_for_update=True)
    if payment is None:
        raise HTTPException(404, detail={"code": "PAYMENT_NOT_FOUND"})
    if payment.status == "refunded":
        return payment
    if not refundable(payment):
        raise HTTPException(409, detail={"code": "PAYMENT_NOT_REFUNDABLE"})
    if payment.mode == paypal.METHOD:
        await paypal.refund(await db.get_one(PayPalSandboxOrder, checkout_id, with_for_update=True), reason)
        settlement = await db.get(ManualTestSettlement, checkout_id, with_for_update=True)
        if settlement is not None and settlement.paid_at is None:
            await db.delete(settlement)
        append_entry(db, payment, "refund", payment.captured_minor)
        payment.status = "refunded"
        payment.reconciled_at = None
        return payment
    payout = await db.get(PaymentEntry, (payment.checkout_id, "settlement"))
    if payout is not None:
        append_entry(db, payment, "payout_reversal", payout.amount_minor,
                     processor=payout.amount_minor, provider=payout.amount_minor)
    capture = await db.get(PaymentEntry, (payment.checkout_id, "capture"))
    if capture is None:
        capture = await db.get(PaymentEntry, (payment.checkout_id, "cancellation_fee"))
    append_entry(
        db, payment, "refund", payment.captured_minor, processor=-capture.processor_minor,
        provider=-capture.provider_minor, platform=-capture.platform_minor,
        processing=-capture.processing_minor, tax=-capture.tax_minor,
    )
    tip = await db.scalar(select(InspectionTip).where(InspectionTip.checkout_id == checkout_id).with_for_update())
    if tip is not None:
        append_entry(db, payment, "tip_refund", tip.amount_minor, processor=-tip.amount_minor, provider=-tip.amount_minor)
        tip.refunded_at = now()
    payment.status = "refunded"
    payment.reconciled_at = None
    return payment


async def settle(db: AsyncSession, provider_id: UUID, currency: str, actor_id: UUID) -> Settlement:
    if not await db.get(Provider, provider_id, with_for_update=True):
        raise HTTPException(404, detail={"code": "PROVIDER_NOT_FOUND"})
    criteria = await payout_criteria(db)
    timestamp = now()
    already_settled = exists(select(PaymentEntry.checkout_id).where(
        PaymentEntry.checkout_id == Payment.checkout_id, PaymentEntry.kind == "settlement",
    ).correlate(Payment))
    remaining_credit = PaymentEntry.provider_minor + tip_amount() - allocated_amount()
    candidates = (await db.execute(
        select(Payment, remaining_credit).join(
            PaymentEntry, (PaymentEntry.checkout_id == Payment.checkout_id) & (PaymentEntry.kind == "capture"),
        ).where(
            Payment.provider_id == provider_id, Payment.currency == currency, Payment.status == "captured",
            Payment.reconciled_at <= timestamp - timedelta(days=criteria.reconciliation_age_days),
            remaining_credit > 0, ~already_settled,
        ).order_by(Payment.checkout_id).limit(500).with_for_update(of=Payment, skip_locked=True)
    )).all()
    available = await provider_available(db, provider_id, currency)
    rows = []
    for payment, amount in candidates:
        if amount <= available:
            rows.append((payment, amount))
            available -= amount
    if not rows:
        raise HTTPException(409, detail={"code": "NO_SETTLEABLE_BALANCE"})
    amount = sum(value for _, value in rows)
    if currency == "DOP" and amount < criteria.minimum_dop_minor:
        raise HTTPException(409, detail={"code": "PAYOUT_MINIMUM_NOT_REACHED"})
    settlement = Settlement(provider_id=provider_id, currency=currency, amount_minor=amount,
                            created_at=timestamp, created_by=actor_id)
    db.add(settlement)
    await db.flush()
    for payment, amount in rows:
        append_entry(db, payment, "settlement", amount, processor=-amount, provider=-amount,
                     settlement_id=settlement.id)
    return settlement


async def cancel_checkout(
    db: AsyncSession, checkout: Checkout, kind: str, *, waive_fee: bool = False, legacy_live: bool = False,
    accepted_fee_minor: int | None = None,
) -> None:
    if checkout.status in {"cancelled", "unfulfilled"}:
        return
    payment = await require_authorization(db, checkout.id)
    quote = await db.get(CheckoutQuote, checkout.id)
    result = await cancellation.preview(db, quote, checkout, payment, waive=waive_fee or kind != "customer",
                                        legacy_live=legacy_live)
    if kind == "customer":
        cancellation.require_confirmed_amount(result, accepted_fee_minor, legacy=result.stage == "legacy")
    terms = cancellation.terms_for_quote(quote)
    share = cancellation.proportion(result.fee_minor, terms.provider_share_bps) if terms and payment.provider_id else 0
    if quote.details["rules"].get("cancellation"):
        payment.cancellation_details = {**result.model_dump(), "provider_minor": share, "policy_id": str(quote.policy_id)}
    await release(db, payment, result.fee_minor, provider_fee=share)
    checkout.status = "cancelled"
    checkout.next_action_at = None
    await db.execute(update(CheckoutOffer).where(
        CheckoutOffer.checkout_id == checkout.id, CheckoutOffer.status.in_(("offered", "queued")),
    ).values(status="withdrawn"))


async def cancel_request_payment(
    db: AsyncSession, request_id: UUID, kind: str, *, waive_fee: bool = False, legacy_live: bool = False,
    accepted_fee_minor: int | None = None,
) -> None:
    checkout = await request_checkout(db, request_id, lock=True)
    if checkout is not None:
        await cancel_checkout(db, checkout, kind, waive_fee=waive_fee, legacy_live=legacy_live,
                              accepted_fee_minor=accepted_fee_minor)
