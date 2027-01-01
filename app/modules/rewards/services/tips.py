"""Propinas: se cobran aparte, sin comisión, y son completas del evaluador."""
from datetime import timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.integrations.payments import client as simulation
from app.modules.auth.repositories.authentication import audit
from app.modules.bookings.models.booking import Booking
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.checkout.models.checkout import Checkout
from app.modules.ledger.models.entry import PaymentEntry
from app.modules.notifications.services.push import enqueue_push
from app.modules.payments.models.payment import Payment
from app.modules.payments.services.payment import append_entry
from app.modules.pricing.models.rate import Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.rewards.models.reward import InspectionTip
from app.modules.rewards.schemas.reward import TipView

OPEN_FOR = timedelta(days=30)


async def booking_payment(db: AsyncSession, booking_id: UUID, customer_id: UUID, *, lock: bool = False):
    query = (select(Payment, Booking.evaluator_name, CalendarBlock.evaluator_id, InspectionRequest.company_id)
             .join(Checkout, Checkout.id == Payment.checkout_id).join(InspectionRequest, InspectionRequest.id == Checkout.request_id)
             .join(Quote, Quote.id == InspectionRequest.quote_id).join(Booking, Booking.request_id == InspectionRequest.id)
             .join(CalendarBlock, CalendarBlock.id == Booking.calendar_block_id).where(Booking.id == booking_id, Quote.customer_id == customer_id))
    row = (await db.execute(query.with_for_update(of=Payment) if lock else query)).one_or_none()
    if row is None:
        raise HTTPException(404, detail={"code": "BOOKING_NOT_FOUND"})
    return row


async def can_tip(db: AsyncSession, payment: Payment) -> bool:
    """Only the test payments can take a second charge for now. A cancelled appointment was charged, but nobody did the work."""
    if payment.mode != "simulated" or payment.status != "captured" or not simulation.available():
        return False
    capture = await db.get(PaymentEntry, (payment.checkout_id, "capture"))
    paid_out = await db.get(PaymentEntry, (payment.checkout_id, "settlement"))
    return capture is not None and capture.created_at > now() - OPEN_FOR and paid_out is None


def view(payment: Payment, name: str, tip: InspectionTip | None, available: bool) -> TipView:
    return TipView(available=available, evaluator_name=name, currency=payment.currency, method_brand=payment.method_brand, method_last4=payment.method_last4,
                   amount_minor=tip.amount_minor if tip else None, created_at=tip.created_at if tip else None)


async def read_tip(db: AsyncSession, booking_id: UUID, customer_id: UUID) -> TipView:
    payment, name, _, _ = await booking_payment(db, booking_id, customer_id)
    tip = await db.get(InspectionTip, booking_id)
    return view(payment, name, tip, tip is None and await can_tip(db, payment))


async def leave_tip(db: AsyncSession, booking_id: UUID, customer_id: UUID, amount_minor: int) -> TipView:
    payment, name, evaluator_id, company_id = await booking_payment(db, booking_id, customer_id, lock=True)
    tip = await db.get(InspectionTip, booking_id)
    if tip is not None:
        # The same answer for a second tap; a different amount is another charge and is refused.
        if tip.amount_minor != amount_minor:
            raise HTTPException(409, detail={"code": "TIP_ALREADY_SENT"})
        return view(payment, name, tip, False)
    if not await can_tip(db, payment):
        raise HTTPException(409, detail={"code": "TIP_UNAVAILABLE"})
    simulation.authorize("sim_approved")
    tip = InspectionTip(booking_id=booking_id, checkout_id=payment.checkout_id, evaluator_id=evaluator_id, company_id=company_id, amount_minor=amount_minor,
                        currency=payment.currency, method_brand=payment.method_brand, method_last4=payment.method_last4, created_at=now())
    db.add(tip)
    append_entry(db, payment, "tip", amount_minor, processor=amount_minor, provider=amount_minor)
    await db.flush()
    audit(db, "inspection_tip_sent", customer_id, booking_id)
    await enqueue_push(db, {evaluator_id}, "tip", booking_id)
    return view(payment, name, tip, False)
