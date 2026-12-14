from datetime import UTC, timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import exists, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.integrations.payments import client as simulation
from app.modules.checkout.models.checkout import Checkout, CheckoutOffer, CheckoutQuote
from app.modules.checkout.repositories.customer_confirmation import accepted_offer
from app.modules.ledger.models.entry import PaymentEntry
from app.modules.payments.models.payment import Payment, Settlement
from app.modules.payments.services.balance import allocated_amount, provider_available
from app.modules.payments.services.test_cards import resolve_simulator_method, simulated_method_display
from app.modules.platform.settings import payout_criteria
from app.modules.providers.models.provider import Provider


def payment_view(payment: Payment) -> dict:
    return {
        "mode": "simulated", "status": payment.status, "reference": payment.reference,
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
    simulation.authorize(await resolve_simulator_method(db, quote.customer_id, method))
    brand, last4 = simulated_method_display(method)
    payment = Payment(
        checkout_id=checkout.id, status="authorized", amount_minor=quote.price["total_minor"],
        currency=quote.price["currency"], captured_minor=0, authorized_at=now(),
        method_brand=brand, method_last4=last4,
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
        validate_authorized_amount(payment, amount, currency)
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
    price = offer.details.get("price", quote.price) if offer else quote.price
    amount = price["total_minor"]
    validate_authorized_amount(payment, amount, price["currency"])
    payment.status = "captured"
    payment.captured_minor = amount
    append_entry(
        db, payment, "capture", amount, processor=amount,
        provider=price["provider_net_minor"], platform=price["platform_net_minor"],
        processing=price["processing_minor"], tax=price["tax_minor"],
    )
    if amount < payment.amount_minor:
        append_entry(db, payment, "release", payment.amount_minor - amount)


def release(db: AsyncSession, payment: Payment, cancellation_fee: int = 0) -> None:
    if payment.status != "authorized":
        return
    if cancellation_fee:
        payment.status = "captured"
        payment.captured_minor = cancellation_fee
        append_entry(db, payment, "cancellation_fee", cancellation_fee,
                     processor=cancellation_fee, platform=cancellation_fee)
    else:
        payment.status = "released"
    remainder = payment.amount_minor - cancellation_fee
    if remainder:
        append_entry(db, payment, "release", remainder)


async def payment_for_admin(db: AsyncSession, checkout_id: UUID) -> Payment:
    payment = await db.get(Payment, checkout_id, with_for_update=True)
    if payment is None:
        raise HTTPException(404, detail={"code": "PAYMENT_NOT_FOUND"})
    return payment


async def refund(db: AsyncSession, checkout_id: UUID) -> Payment:
    payment = await payment_for_admin(db, checkout_id)
    if payment.status == "refunded":
        return payment
    if payment.status != "captured":
        raise HTTPException(409, detail={"code": "PAYMENT_NOT_REFUNDABLE"})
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
    remaining_credit = PaymentEntry.provider_minor - allocated_amount()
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


async def cancel_checkout(db: AsyncSession, checkout: Checkout, kind: str, *, waive_fee: bool = False) -> None:
    if checkout.status in {"cancelled", "unfulfilled"}:
        return
    payment = await require_authorization(db, checkout.id)
    quote = await db.get(CheckoutQuote, checkout.id)
    rules = quote.details["rules"]
    remaining = (quote.starts_at - now()).total_seconds()
    fee = 0
    if not waive_fee and kind == "customer" and checkout.status == "assigned" and remaining <= rules["cancellation_window_minutes"] * 60:
        offer = await db.scalar(accepted_offer(checkout.id))
        price = offer.details.get("price", quote.price) if offer else quote.price
        fee = (price["total_minor"] * rules["cancellation_fee_bps"] + 5_000) // 10_000
    release(db, payment, fee)
    checkout.status = "cancelled"
    checkout.next_action_at = None
    await db.execute(update(CheckoutOffer).where(
        CheckoutOffer.checkout_id == checkout.id, CheckoutOffer.status.in_(("offered", "queued")),
    ).values(status="withdrawn"))


async def cancel_request_payment(db: AsyncSession, request_id: UUID, kind: str, *, waive_fee: bool = False) -> None:
    checkout = await request_checkout(db, request_id, lock=True)
    if checkout is not None:
        await cancel_checkout(db, checkout, kind, waive_fee=waive_fee)
