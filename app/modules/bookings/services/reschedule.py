from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import now
from app.modules.auth.repositories.authentication import audit
from app.modules.availability.models.availability import Availability
from app.modules.availability.services.availability import eligible_evaluator_schedules, fits_weekly_hours
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.journey import BookingJourney
from app.modules.bookings.models.reschedule import BookingReschedule
from app.modules.bookings.models.scheduled import ScheduledRequest
from app.modules.bookings.schedule_rules import MIN_SCHEDULE_LEAD, validate_scheduled_start
from app.modules.bookings.services.booking import booking_view, current_provider
from app.modules.bookings.services.visit import forget_preparation
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.calendar.repositories.calendar_block import fits_center_capacity, overlapping_blocks
from app.modules.catalog.models.service_type import ServiceType
from app.modules.centers.models.center import Center, CenterService
from app.modules.checkout.models.checkout import Checkout, CheckoutQuote
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.inspections.models.inspection import Inspection
from app.modules.notifications.services.push import company_push_users, enqueue_push
from app.modules.payments.services.payment import request_checkout, require_request_authorization, request_technician_requirements
from app.modules.pricing.models.rate import Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.repositories.inspection_request import RequestRecord, request_records
from app.modules.requests.services.inspection_request import read_request
from app.modules.users.models.user import User


def unavailable() -> HTTPException:
    return HTTPException(409, detail={"code": "BOOKING_NOT_RESCHEDULABLE"})


@dataclass
class Schedule:
    record: RequestRecord
    checkout: Checkout | None
    checkout_quote: CheckoutQuote | None
    timezone: str
    hours: list[dict] | None
    center: Center | None
    earliest: datetime
    latest: datetime

    @property
    def duration(self) -> timedelta:
        return self.record.block.ends_at - self.record.block.starts_at


async def load_schedule(db: AsyncSession, booking_id: UUID, customer_id: UUID, *, lock: bool = False) -> Schedule:
    request_id = await db.scalar(request_records().with_only_columns(InspectionRequest.id).where(
        Booking.id == booking_id, Quote.customer_id == customer_id,
    ))
    if request_id is None:
        raise HTTPException(404, detail={"code": "BOOKING_NOT_FOUND"})
    record = await read_request(db, request_id, Quote.customer_id == customer_id, lock=lock)
    checkout = await request_checkout(db, request_id, lock=lock)
    checkout_quote = await db.get(CheckoutQuote, checkout.id) if checkout else None
    timestamp = now()
    window = checkout_quote.details.get("rules", {}).get("cancellation_window_minutes", 0) if checkout_quote else 0
    if (not record.request.scheduled_publication or record.request.status != "confirmed"
            or record.block is None or record.block.status != "confirmed"
            or record.quote.starts_at < timestamp + max(MIN_SCHEDULE_LEAD, timedelta(minutes=window))
            or (checkout and checkout.status != "assigned")):
        raise unavailable()
    journey = await db.get(BookingJourney, booking_id)
    if (journey and journey.departed_at) or await db.scalar(select(Inspection.id).where(Inspection.booking_id == booking_id)):
        raise unavailable()

    provider, market = await current_provider(db, record)
    center = None
    if record.quote.center_id:
        query = select(Center).join(CenterService, CenterService.center_id == Center.id).where(
            Center.id == record.quote.center_id, Center.provider_id == provider.id,
            Center.active.is_(True), CenterService.service_type_id == record.rate.service_type_id,
        )
        center = await db.scalar(query.with_for_update(of=Center) if lock else query)
        if center is None or any(getattr(center, field) != record.quote.center_snapshot[field]
                                 for field in ("address", "latitude", "longitude")):
            raise unavailable()
    profile = await db.get(EvaluatorProfile, record.block.evaluator_id, with_for_update=lock, populate_existing=lock)
    if profile is None or profile.status != "approved":
        raise unavailable()
    capabilities = await request_technician_requirements(db, request_id)
    if capabilities and not set(capabilities).issubset(profile.capabilities):
        raise unavailable()
    hours = None
    if center is not None or not provider.accept_any_request or provider.company_id is not None:
        hours = await db.scalar(eligible_evaluator_schedules(provider, capabilities=capabilities).where(
            Availability.evaluator_id == record.block.evaluator_id,
        ))
        if not hours:
            raise unavailable()
    else:
        evaluator = await db.get(User, record.block.evaluator_id)
        if not evaluator or not evaluator.active or evaluator.email_verified_at is None:
            raise unavailable()
    return Schedule(record, checkout, checkout_quote, market.timezone, hours, center, timestamp + MIN_SCHEDULE_LEAD,
                    timestamp + timedelta(days=get_settings().quote_horizon_days))


async def available(db: AsyncSession, schedule: Schedule, starts: list[datetime]) -> list[datetime]:
    if not starts:
        return []
    record = schedule.record
    first, last = min(starts), max(starts) + schedule.duration
    criterion = CalendarBlock.evaluator_id == record.block.evaluator_id
    if schedule.center:
        criterion = or_(criterion, CalendarBlock.center_id == schedule.center.id)
    blocks = (await db.scalars(select(CalendarBlock).where(
        criterion, CalendarBlock.id != record.block.id, *overlapping_blocks(first, last),
    ))).all()
    evaluator_busy = [(row.starts_at, row.ends_at) for row in blocks if row.evaluator_id == record.block.evaluator_id]
    center_busy = [(row.starts_at, row.ends_at) for row in blocks if schedule.center and row.center_id == schedule.center.id]
    customer_busy = list((await db.execute(select(Quote.starts_at, Quote.ends_at).join(
        InspectionRequest, InspectionRequest.quote_id == Quote.id,
    ).where(Quote.customer_id == record.quote.customer_id, InspectionRequest.id != record.request.id,
            InspectionRequest.status == "confirmed", Quote.starts_at < last, Quote.ends_at > first))).all())
    pending = (await db.execute(select(CheckoutQuote.starts_at, CheckoutQuote.details).join(
        Checkout, Checkout.id == CheckoutQuote.id,
    ).where(CheckoutQuote.customer_id == record.quote.customer_id, Checkout.deadline > now(),
            Checkout.status.in_(("searching", "awaiting_assignment", "awaiting_customer")),
            CheckoutQuote.starts_at < last))).all()
    customer_busy.extend((start, start + timedelta(minutes=details["duration_minutes"])) for start, details in pending)
    return [start for start in starts if slot_fits(schedule, start, evaluator_busy + customer_busy, center_busy)]


def slot_fits(schedule: Schedule, start: datetime, blocked: list, center_busy: list) -> bool:
    end = start + schedule.duration
    local = start.astimezone(ZoneInfo(schedule.timezone))
    if local.minute % 30 or local.second or local.microsecond:
        return False
    if not schedule.earliest <= start <= schedule.latest or start == schedule.record.quote.starts_at:
        return False
    if schedule.hours is not None and not fits_weekly_hours(schedule.hours, start, end, schedule.timezone):
        return False
    if any(left < end and right > start for left, right in blocked):
        return False
    center = schedule.center
    return not center or (fits_weekly_hours(center.hours, start, end, schedule.timezone)
                          and fits_center_capacity(center_busy, center.capacity, start, end))


async def reschedule_slots(db: AsyncSession, booking_id: UUID, customer_id: UUID, day: date | None) -> dict:
    schedule = await load_schedule(db, booking_id, customer_id)
    zone = ZoneInfo(schedule.timezone)
    first, last = schedule.earliest.astimezone(zone).date(), schedule.latest.astimezone(zone).date()
    day = day or min(last, max(first, schedule.record.quote.starts_at.astimezone(zone).date()))
    starts = []
    if first <= day <= last:
        midnight = datetime.combine(day, time.min, zone).astimezone(UTC)
        end = datetime.combine(day + timedelta(days=1), time.min, zone).astimezone(UTC)
        step = timedelta(minutes=30)
        starts = await available(db, schedule, [midnight + step * n for n in range((end - midnight) // step)])
    service = await db.get(ServiceType, schedule.record.rate.service_type_id)
    return {"day": day, "first_day": first, "last_day": last, "starts_at": starts,
            "current_start": schedule.record.quote.starts_at, "timezone": schedule.timezone,
            "service_name": service.name, "evaluator_name": schedule.record.booking.evaluator_name}


async def move_booking(db: AsyncSession, booking_id: UUID, customer_id: UUID, start: datetime, expected: datetime,
                       *, actor_id: UUID | None = None):
    schedule = await load_schedule(db, booking_id, customer_id, lock=True)
    record = schedule.record
    if record.quote.starts_at == start:
        return booking_view(record)
    if record.quote.starts_at != expected:
        raise HTTPException(409, detail={"code": "BOOKING_RESCHEDULE_CHANGED"})
    timestamp = now()
    validate_scheduled_start(start, timestamp)
    if not await available(db, schedule, [start]):
        raise HTTPException(409, detail={"code": "BOOKING_RESCHEDULE_SLOT_UNAVAILABLE"})
    await require_request_authorization(db, record.request.id)
    end = start + schedule.duration
    event = BookingReschedule(booking_id=booking_id, customer_id=customer_id, previous_start=record.quote.starts_at,
        previous_end=record.quote.ends_at, starts_at=start, ends_at=end, created_at=timestamp)
    db.add(event)
    record.block.starts_at = record.quote.starts_at = start
    record.block.ends_at = record.quote.ends_at = end
    if schedule.checkout is not None:
        schedule.checkout_quote.starts_at = schedule.checkout.deadline = start
    try:
        await db.flush()
    except IntegrityError as error:
        if getattr(error.orig, "sqlstate", None) == "23P01":
            raise HTTPException(409, detail={"code": "BOOKING_RESCHEDULE_SLOT_UNAVAILABLE"}) from None
        raise
    await db.execute(update(ScheduledRequest).where(ScheduledRequest.booking_id == booking_id).values(
        starts_at=start, updated_at=timestamp,
    ))
    await forget_preparation(db, booking_id)
    audit(db, "booking_rescheduled", actor_id or customer_id, booking_id)
    await enqueue_push(db, {record.block.evaluator_id}, "rescheduled", booking_id, event_id=event.id)
    await enqueue_push(db, {customer_id}, "booking_updated", booking_id, event_id=event.id)
    if record.request.company_id and get_settings().expo_push_enabled:
        company_id = record.request.company_id
        await enqueue_push(db, await company_push_users(db, company_id, "cancelled"), "company_update", company_id, event_id=event.id)
    await db.execute(text("SELECT pg_notify('evaluator_realtime', 'refresh')"))
    return booking_view(record)
