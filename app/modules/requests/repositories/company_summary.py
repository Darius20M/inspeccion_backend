from datetime import datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.journey import BookingJourney
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.checkout.models.checkout import Checkout, CheckoutQuote
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.inspections.models.inspection import Inspection
from app.modules.ledger.models.entry import PaymentEntry
from app.modules.markets.models.market import Market
from app.modules.memberships.models.membership import CompanyMembership
from app.modules.payments.models.payment import ManualTestSettlement, Payment
from app.modules.pricing.models.rate import Quote
from app.modules.providers.models.provider import Provider
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.schemas.inspection_request import CompanySummary, TeamActivity
from app.modules.users.models.user import User

DEFAULT_TIMEZONE = "America/Santo_Domingo"
DEFAULT_CURRENCY = "DOP"


def _period_starts(timestamp: datetime, timezone: str) -> tuple[datetime, datetime]:
    """Local midnight and the Monday of the same week."""
    today = timestamp.astimezone(ZoneInfo(timezone)).replace(hour=0, minute=0, second=0, microsecond=0)
    return today, today - timedelta(days=today.weekday())


async def _income_by_day(db: AsyncSession, provider_id: UUID, currency: str, week: datetime, timezone: str) -> list[int]:
    """What the company earned each day of the week, Monday first."""
    def day(created_at):
        return func.date(func.timezone(timezone, created_at)).label("day")

    entries = await db.execute(
        select(day(PaymentEntry.created_at), func.sum(PaymentEntry.provider_minor).label("amount"))
        .join(Payment, Payment.checkout_id == PaymentEntry.checkout_id)
        .where(Payment.provider_id == provider_id, Payment.currency == currency, PaymentEntry.created_at >= week,
               PaymentEntry.kind.in_(("capture", "cancellation_fee", "refund")))
        .group_by("day")
    )
    settlements = await db.execute(
        select(day(ManualTestSettlement.created_at), func.sum(ManualTestSettlement.amount_minor).label("amount"))
        .where(ManualTestSettlement.provider_id == provider_id, ManualTestSettlement.currency == currency,
               ManualTestSettlement.created_at >= week)
        .group_by("day")
    )
    days = [0] * 7
    for row in (*entries, *settlements):
        days[(row.day - week.date()).days] += int(row.amount)
    return days


async def _team(db: AsyncSession, company_id: UUID) -> list[TeamActivity]:
    """Approved evaluators with the appointment each one is on right now, if any."""
    members = (await db.execute(
        select(User.id, User.full_name,
               func.coalesce(User.phone, EvaluatorProfile.personal_details["phone"].as_string()).label("phone"))
        .join(CompanyMembership, CompanyMembership.user_id == User.id)
        .join(EvaluatorProfile, EvaluatorProfile.user_id == User.id)
        .where(CompanyMembership.company_id == company_id, CompanyMembership.active.is_(True),
               CompanyMembership.role == "EVALUATOR", EvaluatorProfile.status == "approved", User.active.is_(True))
        .order_by(User.full_name, User.id)
    )).all()
    jobs = await db.execute(
        select(CalendarBlock.evaluator_id, InspectionRequest.id.label("request_id"), Inspection.id.label("inspection_id"), BookingJourney.arrived_at,
               BookingJourney.latitude, BookingJourney.longitude, Quote.destination_latitude, Quote.destination_longitude,
               Quote.center_snapshot, CheckoutQuote.details["vehicle_description"].as_string().label("vehicle"))
        .select_from(InspectionRequest)
        .join(Quote, Quote.id == InspectionRequest.quote_id)
        .join(Booking, Booking.request_id == InspectionRequest.id)
        .join(CalendarBlock, CalendarBlock.id == Booking.calendar_block_id)
        .outerjoin(BookingJourney, BookingJourney.booking_id == Booking.id)
        .outerjoin(Inspection, Inspection.booking_id == Booking.id)
        .outerjoin(Checkout, Checkout.request_id == InspectionRequest.id)
        .outerjoin(CheckoutQuote, CheckoutQuote.id == Checkout.id)
        .where(InspectionRequest.company_id == company_id, InspectionRequest.status == "confirmed",
               or_(Inspection.status == "draft", and_(Inspection.id.is_(None), BookingJourney.departed_at.is_not(None))))
        # The latest one wins when an older inspection was left open.
        .order_by(Quote.starts_at)
    )
    current = {job.evaluator_id: job for job in jobs}
    result = []
    for member in members:
        job = current.get(member.id)
        if job is None:
            result.append(TeamActivity(id=member.id, full_name=member.full_name, phone=member.phone, status="free"))
            continue
        status = "evaluating" if job.inspection_id else "arrived" if job.arrived_at else "on_the_way"
        # On the road the live position; at the appointment its address, which the company already knows.
        if status == "on_the_way":
            point = (job.latitude, job.longitude)
        elif job.center_snapshot:
            point = (job.center_snapshot.get("latitude"), job.center_snapshot.get("longitude"))
        else:
            point = (job.destination_latitude, job.destination_longitude)
        position = None if None in point else {"latitude": point[0], "longitude": point[1]}
        result.append(TeamActivity(id=member.id, full_name=member.full_name, phone=member.phone, status=status,
                                   request_id=job.request_id, vehicle_description=job.vehicle, position=position))
    order = {"evaluating": 0, "arrived": 1, "on_the_way": 2, "free": 3}
    return sorted(result, key=lambda person: order[person.status])


async def company_summary(db: AsyncSession, company_id: UUID) -> CompanySummary:
    timestamp = now()
    provider = (await db.execute(
        select(Provider.id, Market.timezone, Market.currency).join(Market, Market.id == Provider.market_id)
        .where(Provider.company_id == company_id)
    )).one_or_none()
    timezone = provider.timezone if provider else DEFAULT_TIMEZONE
    currency = provider.currency if provider else DEFAULT_CURRENCY
    today, week = _period_starts(timestamp, timezone)
    counts = (await db.execute(
        select(
            func.count().filter(InspectionRequest.created_at >= today).label("today"),
            func.count().filter(InspectionRequest.status.in_(("awaiting_assignment", "confirmed")), Quote.starts_at >= today,
                                Quote.starts_at < today + timedelta(days=1)).label("appointments"),
            func.count().filter(InspectionRequest.status == "awaiting_assignment",
                                Quote.starts_at > timestamp).label("unassigned"),
            func.count().filter(InspectionRequest.status == "confirmed", Inspection.status == "draft").label("running"),
            func.count().filter(Inspection.submitted_at >= week).label("completed"),
        )
        .select_from(InspectionRequest).join(Quote, Quote.id == InspectionRequest.quote_id)
        .outerjoin(Booking, Booking.request_id == InspectionRequest.id)
        .outerjoin(Inspection, Inspection.booking_id == Booking.id)
        .where(InspectionRequest.company_id == company_id)
    )).one()
    income = await _income_by_day(db, provider.id, currency, week, timezone) if provider else [0] * 7
    return CompanySummary(
        timezone=timezone, currency=currency, requests_today=counts.today, appointments_today=counts.appointments,
        awaiting_assignment=counts.unassigned,
        in_progress=counts.running, completed_this_week=counts.completed,
        income_this_week_minor=sum(income), income_by_day_minor=income,
        team=await _team(db, company_id),
    )
