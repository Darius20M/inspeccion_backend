"""What an administrator can do with an appointment when the people in it cannot."""
from datetime import date, datetime, time, timedelta
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime
from sqlalchemy import and_, or_, select, text, true

from app.api.dependencies import Database
from app.core.security import now
from app.modules.auth.repositories.authentication import audit
from app.modules.auth.schemas.authentication import Input, Reason
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import PlatformAdmin, auth_ip_budget
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.journey import BookingJourney
from app.modules.bookings.services.booking import confirm_booking, list_eligible_evaluators, reassign_booking
from app.modules.bookings.services.reschedule import load_schedule, move_booking, reschedule_slots
from app.modules.catalog.models.service_type import ServiceType
from app.modules.checkout.models.checkout import CheckoutOffer, CheckoutQuote
from app.modules.checkout.services.fulfillment import relinquish
from app.modules.companies.services.alerts import alert_managers
from app.modules.inspections.models.inspection import Inspection
from app.modules.notifications.services.push import enqueue_push
from app.modules.payments.models.payment import Payment
from app.modules.payments.services import payment as payments
from app.modules.platform.bookings import VEHICLE, Customer, booking_rows, count_bookings, matches
from app.modules.platform.search import normalize
from app.modules.pricing.models.rate import Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.repositories.inspection_request import RequestRecord
from app.modules.requests.services.inspection_request import cancel_inspection, read_request

router = APIRouter(tags=["platform administration"], dependencies=[Depends(auth_ip_budget)])
ZONE = ZoneInfo("America/Santo_Domingo")

CONFIRMED = InspectionRequest.status == "confirmed"
MOVING = or_(Inspection.status == "draft", and_(Inspection.id.is_(None), BookingJourney.departed_at.is_not(None)))
STATES = {
    "waiting": InspectionRequest.status == "awaiting_assignment",
    "upcoming": and_(CONFIRMED, Inspection.id.is_(None), BookingJourney.departed_at.is_(None)),
    "active": and_(CONFIRMED, MOVING),
    "done": and_(CONFIRMED, Inspection.status == "submitted"),
    "cancelled": InspectionRequest.status == "cancelled",
}


class Because(Input):
    reason: Reason


class Assign(Input):
    evaluator_id: UUID


class Move(Input):
    starts_at: AwareDatetime
    expected_start: AwareDatetime


@router.get("/admin/control/bookings")
async def list_bookings(
    db: Database, identity: PlatformAdmin, state: Literal["waiting", "upcoming", "active", "done", "cancelled"] | None = None,
    q: Annotated[str, Query(max_length=120)] = "", since: date | None = None, until: date | None = None,
    company_id: UUID | None = None, offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
):
    filters = []
    if words := normalize(q).split():
        filters.append(matches(words, Customer.full_name, Customer.email, Booking.evaluator_name,
                               InspectionRequest.provider_name, VEHICLE, ServiceType.name))
    if since:
        filters.append(Quote.starts_at >= datetime.combine(since, time(), ZONE))
    if until:
        filters.append(Quote.starts_at < datetime.combine(until, time(), ZONE) + timedelta(days=1))
    if company_id:
        filters.append(InspectionRequest.company_id == company_id)
    chosen = [*filters, STATES[state]] if state else filters
    order = (Quote.starts_at, InspectionRequest.id) if state in {"waiting", "upcoming", "active"} else None
    return {
        "counts": {key: await count_bookings(db, *filters, value) for key, value in STATES.items()},
        "total": await count_bookings(db, *chosen),
        "items": await booking_rows(db, *chosen, order=order, offset=offset, limit=limit),
    }


async def refusal(check) -> str | None:
    """Why something cannot be done right now, or null when it can."""
    try:
        await check
    except HTTPException as error:
        return error.detail["code"] if isinstance(error.detail, dict) else "NOT_AVAILABLE"
    return None


async def accepted(db: Database, request_id: UUID) -> tuple[CheckoutOffer, CheckoutQuote] | None:
    checkout = await payments.request_checkout(db, request_id)
    if checkout is None:
        return None
    return (await db.execute(select(CheckoutOffer, CheckoutQuote).join(CheckoutQuote, CheckoutQuote.id == CheckoutOffer.checkout_id)
                             .where(CheckoutOffer.checkout_id == checkout.id, CheckoutOffer.status == "accepted"))).one_or_none()


async def replaceable(db: Database, record: RequestRecord) -> UUID | None:
    """The accepted offer that can go back to the search. A customer who chose this evaluator is not moved to another."""
    if record.request.status != "confirmed" or record.request.company_id or record.request.scheduled_publication:
        return None
    found = await accepted(db, record.request.id)
    return found[0].id if found and found[1].channel == "automatic" else None


async def started(db: Database, record: RequestRecord) -> bool:
    return record.booking is not None and bool(await db.scalar(select(Inspection.id).where(Inspection.booking_id == record.booking.id)))


async def request_payment(db: Database, request_id: UUID) -> Payment | None:
    return await db.scalar(select(Payment).join(CheckoutOffer, CheckoutOffer.checkout_id == Payment.checkout_id)
                           .join(InspectionRequest, InspectionRequest.quote_id == CheckoutOffer.booking_quote_id)
                           .where(InspectionRequest.id == request_id))


@router.get("/admin/control/bookings/{request_id}/options")
async def booking_options(request_id: UUID, db: Database, identity: PlatformAdmin):
    record = await read_request(db, request_id, true())
    open_booking = record.request.status in {"confirmed", "awaiting_assignment"} and not await started(db, record)
    evaluators: list = []
    if open_booking and record.request.company_id:
        try:
            evaluators = await list_eligible_evaluators(db, record)
        except HTTPException:
            evaluators = []
    payment = await request_payment(db, request_id)
    movable = open_booking and record.booking is not None and await refusal(
        load_schedule(db, record.booking.id, record.quote.customer_id)) is None
    return {
        "cancel": open_booking, "move": movable, "assign": bool(open_booking and record.request.company_id),
        "replace": bool(open_booking and await replaceable(db, record)),
        "evaluators": [{"id": row.id, "full_name": row.full_name} for row in evaluators],
        "payment": {"checkout_id": payment.checkout_id, "status": payment.status, "mode": payment.mode, "currency": payment.currency,
                    "captured_minor": payment.captured_minor, "refundable": payments.refundable(payment)} if payment else None,
    }


@router.post("/admin/control/bookings/{request_id}/cancel")
async def cancel_booking(request_id: UUID, data: Because, db: Database, identity: PlatformAdmin):
    """Nobody is charged and nobody gets a mark: the platform decided it."""
    actor = await confirm_current_session(db, identity)
    record = await read_request(db, request_id, true(), lock=True)
    if record.request.status == "cancelled":
        return {"status": "cancelled"}
    if record.request.status not in {"confirmed", "awaiting_assignment"} or await started(db, record):
        raise HTTPException(409, detail={"code": "BOOKING_NOT_CANCELLABLE"})
    await cancel_inspection(db, record.request, record.quote.starts_at, None, "system", data.reason, record.block, force=True)
    await payments.cancel_request_payment(db, request_id, "system")
    if record.booking is None:
        await enqueue_push(db, {record.quote.customer_id}, "platform_cancelled_request", request_id)
    else:
        await enqueue_push(db, {record.quote.customer_id}, "platform_cancelled_booking", record.booking.id)
        await enqueue_push(db, {record.block.evaluator_id}, "platform_cancelled_visit", record.booking.id)
    await alert_managers(db, record.request.company_id, "cancelled", "company_cancelled_by_admin", request_id)
    audit(db, "booking_cancelled_by_admin", actor.id, request_id)
    await db.execute(text("SELECT pg_notify('evaluator_realtime', 'refresh')"))
    return {"status": "cancelled"}


@router.post("/admin/control/bookings/{request_id}/replace")
async def replace_evaluator(request_id: UUID, data: Because, db: Database, identity: PlatformAdmin):
    """Take the appointment from its evaluator and look for another one at the same price."""
    actor = await confirm_current_session(db, identity)
    record = await read_request(db, request_id, true())
    offer_id = await replaceable(db, record)
    if offer_id is None or await started(db, record):
        raise HTTPException(409, detail={"code": "REQUEST_NOT_ASSIGNABLE"})
    evaluator_id, booking_id = record.block.evaluator_id, record.booking.id
    await relinquish(db, None, offer_id, data.reason)
    await enqueue_push(db, {evaluator_id}, "platform_cancelled_visit", booking_id)
    audit(db, "booking_replaced_by_admin", actor.id, request_id)
    return {"status": "searching"}


@router.post("/admin/control/bookings/{request_id}/assign")
async def assign_evaluator(request_id: UUID, data: Assign, db: Database, identity: PlatformAdmin):
    actor = await confirm_current_session(db, identity)
    record = await read_request(db, request_id, true(), lock=True, lock_customer=True)
    if not record.request.company_id:
        raise HTTPException(409, detail={"code": "REQUEST_NOT_ASSIGNABLE"})
    if record.request.status == "confirmed":
        await reassign_booking(db, record, data.evaluator_id, actor.id)
    else:
        await confirm_booking(db, record, data.evaluator_id, actor.id)
    return {"evaluator_id": data.evaluator_id}


async def owned(db: Database, request_id: UUID) -> tuple[UUID, UUID]:
    record = await read_request(db, request_id, true())
    if record.booking is None:
        raise HTTPException(409, detail={"code": "BOOKING_NOT_RESCHEDULABLE"})
    return record.booking.id, record.quote.customer_id


@router.get("/admin/control/bookings/{request_id}/slots")
async def booking_slots(request_id: UUID, db: Database, identity: PlatformAdmin, day: date | None = None):
    return await reschedule_slots(db, *await owned(db, request_id), day)


@router.post("/admin/control/bookings/{request_id}/move")
async def move(request_id: UUID, data: Move, db: Database, identity: PlatformAdmin):
    actor = await confirm_current_session(db, identity)
    await move_booking(db, *await owned(db, request_id), data.starts_at, data.expected_start, actor_id=actor.id)
    return {"starts_at": data.starts_at}


@router.post("/admin/control/bookings/{request_id}/refund")
async def refund_booking(request_id: UUID, data: Because, db: Database, identity: PlatformAdmin):
    """Return the whole charge through the same way it was paid."""
    actor = await confirm_current_session(db, identity)
    payment = await request_payment(db, request_id)
    if payment is None:
        raise HTTPException(404, detail={"code": "PAYMENT_NOT_FOUND"})
    if payment.status != "refunded":
        payment = await payments.refund(db, payment.checkout_id, reason=data.reason)
        audit(db, "checkout_payment_refunded", actor.id, payment.checkout_id)
        customer_id = await db.scalar(select(CheckoutQuote.customer_id).where(CheckoutQuote.id == payment.checkout_id))
        await enqueue_push(db, {customer_id}, "payment_refunded", payment.checkout_id)
    return {"status": payment.status, "captured_minor": payment.captured_minor, "currency": payment.currency, "at": now()}
