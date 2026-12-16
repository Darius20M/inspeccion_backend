from typing import get_args
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.bookings.models.booking import Booking
from app.modules.checkout.models.checkout import Checkout, CheckoutPolicy, CheckoutQuote
from app.modules.ledger.models.entry import PaymentEntry
from app.modules.markets.models.market import Market
from app.modules.payments.models.payment import DLocalGoSandboxOrder, Payment, PayPalSandboxOrder
from app.modules.payments.schemas.payment import (
    CustomerMovementKind, CustomerPaymentMovement, CustomerPaymentView,
)
from app.modules.payments.services import paypal_sandbox


def pending_payment_operation():
    # A hosted attempt also has a deadline. A fee value (including zero) marks a requested release.
    cancellation_fee = func.coalesce(*(
        select(order.release_fee_minor)
        .where(order.quote_id == Payment.checkout_id, order.release_due_at.is_not(None), Payment.mode == mode)
        .correlate(Payment).scalar_subquery()
        for mode, order in (("paypal_sandbox", PayPalSandboxOrder), ("dlocal_go_sandbox", DLocalGoSandboxOrder))
    ))
    return case(
        (Payment.status != "authorized", None),
        (cancellation_fee > 0, "cancellation_fee"),
        (cancellation_fee == 0, "release"),
    ).label("pending_operation")


async def read_customer_payment(db: AsyncSession, customer_id: UUID, checkout_id: UUID) -> CustomerPaymentView:
    rows = (await db.execute(
        select(Payment, PaymentEntry, Booking.id, Market.timezone, pending_payment_operation())
        .join(Checkout, Checkout.id == Payment.checkout_id)
        .join(CheckoutQuote, CheckoutQuote.id == Checkout.id)
        .join(CheckoutPolicy, CheckoutPolicy.id == CheckoutQuote.policy_id)
        .join(Market, Market.id == CheckoutPolicy.market_id)
        .outerjoin(Booking, (Booking.request_id == Checkout.request_id) & (Checkout.status != "awaiting_customer"))
        .outerjoin(PaymentEntry, (PaymentEntry.checkout_id == Payment.checkout_id)
                   & PaymentEntry.kind.in_(get_args(CustomerMovementKind)))
        .where(CheckoutQuote.customer_id == customer_id, Payment.checkout_id == checkout_id)
        .order_by(PaymentEntry.created_at.desc(), PaymentEntry.kind)
    )).all()
    if not rows:
        raise HTTPException(404, detail={"code": "PAYMENT_NOT_FOUND"})
    payment, _, booking_id, timezone, pending_operation = rows[0]
    paypal_amount = None
    if payment.mode == paypal_sandbox.METHOD:
        order = await db.get_one(PayPalSandboxOrder, checkout_id)
        paypal_amount = order.usd_minor if payment.status == "authorized" else paypal_sandbox.usd_minor(
            payment.captured_minor, order.dop_per_usd,
        )
    return CustomerPaymentView(
        mode=payment.mode, reference=payment.reference, status=payment.status, booking_id=booking_id,
        amount_minor=payment.amount_minor, captured_minor=payment.captured_minor, currency=payment.currency,
        timezone=timezone, method_brand=payment.method_brand, method_last4=payment.method_last4,
        paypal_usd_minor=paypal_amount, pending_operation=pending_operation,
        movements=[CustomerPaymentMovement.model_validate(entry, from_attributes=True)
                   for _, entry, _, _, _ in rows if entry is not None],
    )
