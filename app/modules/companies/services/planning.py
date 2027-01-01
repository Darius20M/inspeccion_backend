"""El calendario del equipo: horarios, días libres y las citas de la semana."""
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.auth.repositories.authentication import audit
from app.modules.availability.models.availability import Availability
from app.modules.availability.schemas.availability import HoursWindow
from app.modules.bookings.journey_status import journey_status
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.journey import BookingJourney
from app.modules.calendar.models.calendar_block import ACTIVE_BLOCKS, CalendarBlock
from app.modules.calendar.repositories.calendar_block import release_expired
from app.modules.checkout.repositories.activity_vehicles import appointment_vehicles
from app.modules.companies.schemas.workspace import CalendarEvaluator, CalendarVisit, CompanyCalendar, DayOff, DayOffInput
from app.modules.companies.services.company import company_access
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.inspections.models.inspection import Inspection
from app.modules.memberships.models.membership import CompanyMembership
from app.modules.pricing.models.rate import Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.repositories.company_payments import provider_market
from app.modules.users.models.user import User


def team_evaluators(company_id: UUID):
    return (select(User.id, User.full_name).join(CompanyMembership, CompanyMembership.user_id == User.id)
            .join(EvaluatorProfile, EvaluatorProfile.user_id == User.id)
            .where(CompanyMembership.company_id == company_id, CompanyMembership.active.is_(True), CompanyMembership.role == "EVALUATOR",
                   EvaluatorProfile.status == "approved", User.active.is_(True)).order_by(User.full_name, User.id))


async def require_team_evaluator(db: AsyncSession, company_id: UUID, evaluator_id: UUID) -> None:
    if (await db.execute(team_evaluators(company_id).where(User.id == evaluator_id))).one_or_none() is None:
        raise HTTPException(404, detail={"code": "COMPANY_EVALUATOR_NOT_FOUND"})


def visit_state(status: str, journey: BookingJourney | None, inspection_status: str | None) -> str:
    if status == "awaiting_assignment":
        return "awaiting"
    state = journey_status(inspection_status=inspection_status, departed=bool(journey and journey.departed_at),
                           arrived=bool(journey and journey.arrived_at), cancelled=status == "cancelled")
    return {"assigned": "scheduled", "en_route": "on_the_way", "in_progress": "evaluating"}.get(state, state)


def day_off_view(block: CalendarBlock, company_id: UUID, zone: ZoneInfo) -> DayOff:
    own = block.company_id != company_id
    return DayOff(id=block.id, starts_on=block.starts_at.astimezone(zone).date(),
                  ends_on=(block.ends_at - timedelta(microseconds=1)).astimezone(zone).date(), own=own,
                  # What the evaluator does with their own time is not the company's business.
                  note=None if own else block.note)


async def days_off(db: AsyncSession, evaluators: list[UUID], start: datetime, end: datetime | None, company_id: UUID,
                   zone: ZoneInfo) -> dict[UUID, list[DayOff]]:
    query = select(CalendarBlock).where(
        CalendarBlock.evaluator_id.in_(evaluators), CalendarBlock.source == "manual", CalendarBlock.status.in_(ACTIVE_BLOCKS),
        CalendarBlock.ends_at > start).order_by(CalendarBlock.starts_at)
    if end is not None:
        query = query.where(CalendarBlock.starts_at < end)
    result: dict[UUID, list[DayOff]] = defaultdict(list)
    for block in await db.scalars(query):
        result[block.evaluator_id].append(day_off_view(block, company_id, zone))
    return result


async def company_calendar(db: AsyncSession, company_id: UUID, day: date | None) -> CompanyCalendar:
    _, timezone, _ = await provider_market(db, company_id)
    zone = ZoneInfo(timezone)
    day = day or now().astimezone(zone).date()
    monday = day - timedelta(days=day.weekday())
    start, end = (datetime.combine(value, time.min, zone) for value in (monday, monday + timedelta(days=7)))
    people = (await db.execute(team_evaluators(company_id))).all()
    ids = [person.id for person in people]
    hours = dict((await db.execute(select(Availability.evaluator_id, Availability.hours).where(
        Availability.company_id == company_id, Availability.evaluator_id.in_(ids)))).tuples().all())
    absences = await days_off(db, ids, start, end, company_id, zone)
    rows = (await db.execute(
        select(InspectionRequest.id, InspectionRequest.status, Quote.id.label("quote_id"), Quote.starts_at, Quote.ends_at,
               CalendarBlock.evaluator_id, BookingJourney, Inspection.status.label("inspection_status"))
        .join(Quote, Quote.id == InspectionRequest.quote_id).outerjoin(Booking, Booking.request_id == InspectionRequest.id)
        .outerjoin(CalendarBlock, CalendarBlock.id == Booking.calendar_block_id)
        .outerjoin(BookingJourney, BookingJourney.booking_id == Booking.id).outerjoin(Inspection, Inspection.booking_id == Booking.id)
        .where(InspectionRequest.company_id == company_id, InspectionRequest.status.in_(("awaiting_assignment", "confirmed")),
               Quote.starts_at >= start, Quote.starts_at < end)
        .order_by(Quote.starts_at))).all()
    vehicles = await appointment_vehicles(db, [row.quote_id for row in rows])
    visits = [CalendarVisit(
        request_id=row.id, evaluator_id=row.evaluator_id, starts_at=row.starts_at.astimezone(UTC), ends_at=row.ends_at.astimezone(UTC),
        vehicle_description=vehicles.get(row.quote_id, {}).get("vehicle_description"),
        vehicle_photo_url=vehicles.get(row.quote_id, {}).get("vehicle_photo_url"),
        state=visit_state(row.status, row.BookingJourney, row.inspection_status),
    ) for row in rows if row.status == "confirmed" or row.starts_at > now()]
    return CompanyCalendar(timezone=timezone, week_start=monday, visits=visits, evaluators=[
        CalendarEvaluator(id=person.id, full_name=person.full_name, hours=hours.get(person.id, []), days_off=absences.get(person.id, []))
        for person in people])


async def evaluator_plan(db: AsyncSession, company_id: UUID, evaluator_id: UUID) -> CalendarEvaluator:
    await require_team_evaluator(db, company_id, evaluator_id)
    _, timezone, _ = await provider_market(db, company_id)
    person = await db.get_one(User, evaluator_id)
    row = await db.scalar(select(Availability).where(Availability.evaluator_id == evaluator_id, Availability.company_id == company_id))
    absences = await days_off(db, [evaluator_id], now(), None, company_id, ZoneInfo(timezone))
    return CalendarEvaluator(id=evaluator_id, full_name=person.full_name, hours=row.hours if row else [], days_off=absences.get(evaluator_id, []))


async def save_hours(db: AsyncSession, company_id: UUID, evaluator_id: UUID, actor_id: UUID, hours: list[HoursWindow]) -> None:
    await company_access(db, company_id, actor_id, permission="assign", lock=True)
    await require_team_evaluator(db, company_id, evaluator_id)
    values = [window.model_dump() for window in hours]
    row = await db.scalar(select(Availability).where(
        Availability.evaluator_id == evaluator_id, Availability.company_id == company_id).with_for_update())
    if row is None:
        db.add(Availability(evaluator_id=evaluator_id, company_id=company_id, hours=values))
    else:
        row.hours = values
    audit(db, "company_evaluator_hours_updated", actor_id, evaluator_id)


async def add_day_off(db: AsyncSession, company_id: UUID, evaluator_id: UUID, actor_id: UUID, data: DayOffInput) -> None:
    await company_access(db, company_id, actor_id, permission="assign", lock=True)
    await require_team_evaluator(db, company_id, evaluator_id)
    _, timezone, _ = await provider_market(db, company_id)
    zone, timestamp = ZoneInfo(timezone), now()
    # A day off given today starts now: whatever already happened stays as it was.
    starts_at = max(datetime.combine(data.starts_on, time.min, zone), timestamp)
    ends_at = datetime.combine(data.ends_on + timedelta(days=1), time.min, zone)
    if ends_at <= starts_at or ends_at > timestamp + timedelta(days=366):
        raise HTTPException(422, detail={"code": "INVALID_CALENDAR_INTERVAL"})
    await db.get(EvaluatorProfile, evaluator_id, with_for_update=True)
    await release_expired(db, evaluator_id)
    block = CalendarBlock(evaluator_id=evaluator_id, company_id=company_id, note=data.note or None, source="manual", status="confirmed",
                          starts_at=starts_at, ends_at=ends_at)
    db.add(block)
    try:
        await db.flush()
    except IntegrityError as error:
        if getattr(error.orig, "sqlstate", None) == "23P01":
            raise HTTPException(409, detail={"code": "CALENDAR_OVERLAP"}) from None
        raise
    audit(db, "company_day_off_created", actor_id, block.id)


async def remove_day_off(db: AsyncSession, company_id: UUID, evaluator_id: UUID, actor_id: UUID, block_id: UUID) -> None:
    await company_access(db, company_id, actor_id, permission="assign", lock=True)
    block = await db.get(CalendarBlock, block_id, with_for_update=True)
    if block is None or (block.company_id, block.evaluator_id, block.source) != (company_id, evaluator_id, "manual"):
        raise HTTPException(404, detail={"code": "CALENDAR_BLOCK_NOT_FOUND"})
    if block.status != "cancelled":
        block.status = "cancelled"
        audit(db, "company_day_off_cancelled", actor_id, block.id)
