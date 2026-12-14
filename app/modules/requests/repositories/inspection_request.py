from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, func, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.reschedule import BookingReschedule
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.companies.models.company import Company
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.inspections.models.inspection import Inspection
from app.modules.inspections.models.rating import InspectionRating
from app.modules.memberships.models.membership import CompanyMembership
from app.modules.pricing.models.rate import ProviderRate, Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.users.models.user import UserRole

SHOP_MANAGERS = ("OWNER", "ADMIN")


@dataclass
class RequestRecord:
    request: InspectionRequest
    quote: Quote
    rate: ProviderRate
    booking: Booking | None
    block: CalendarBlock | None
    updated_at: datetime | None = None


def request_records():
    return (
        select(InspectionRequest, Quote, ProviderRate, Booking, CalendarBlock)
        .join(Quote, Quote.id == InspectionRequest.quote_id)
        .join(ProviderRate, ProviderRate.id == Quote.rate_id)
        .outerjoin(Booking, Booking.request_id == InspectionRequest.id)
        .outerjoin(CalendarBlock, CalendarBlock.id == Booking.calendar_block_id)
    )


def reservation_activity_at():
    delivered = select(Inspection.submitted_at).where(Inspection.booking_id == Booking.id).correlate(Booking).scalar_subquery()
    rescheduled = select(func.max(BookingReschedule.created_at)).where(
        BookingReschedule.booking_id == Booking.id,
    ).correlate(Booking).scalar_subquery()
    rated = select(InspectionRating.created_at).where(InspectionRating.booking_id == Booking.id).correlate(Booking).scalar_subquery()
    return func.greatest(InspectionRequest.created_at, InspectionRequest.cancelled_at, Booking.confirmed_at,
                         delivered, rescheduled, rated)


def company_booking_member(user_id: UUID, roles: tuple[str, ...]):
    return select(CompanyMembership.company_id).join(Company).where(
        CompanyMembership.company_id == InspectionRequest.company_id,
        CompanyMembership.user_id == user_id, CompanyMembership.active.is_(True),
        CompanyMembership.role.in_(roles), Company.status == "approved",
    ).correlate(InspectionRequest).exists()


def assigned_evaluator_access(user_id: UUID, *, include_cancelled: bool = False, include_cancelled_live: bool = False):
    approved = select(EvaluatorProfile.user_id).where(
        EvaluatorProfile.user_id == user_id, EvaluatorProfile.status == "approved",
    ).exists()
    global_evaluator = select(UserRole.user_id).where(
        UserRole.user_id == user_id, UserRole.role == "EVALUATOR", UserRole.status == "active",
    ).exists()
    independent = and_(InspectionRequest.company_id.is_(None), global_evaluator)
    status = InspectionRequest.status == "confirmed"
    if include_cancelled_live:
        status = or_(status, InspectionRequest.status == "cancelled")
    elif include_cancelled:
        status = or_(status, and_(InspectionRequest.scheduled_publication, InspectionRequest.status == "cancelled"))
    return and_(
        CalendarBlock.evaluator_id == user_id, status, approved,
        or_(company_booking_member(user_id, ("EVALUATOR",)), independent),
    )


def booking_access(user_id: UUID, *, include_cancelled: bool = False):
    return or_(Quote.customer_id == user_id, company_booking_member(user_id, SHOP_MANAGERS),
               assigned_evaluator_access(user_id, include_cancelled=include_cancelled))


async def request_page(
    db: AsyncSession, scope, before: UUID | None, limit: int, *, booking_cursor: bool = False, starts_at_desc: bool = False,
    updated_at_desc: bool = False,
) -> list[RequestRecord]:
    query = request_records().where(scope)
    date = Quote.starts_at if starts_at_desc else InspectionRequest.created_at
    if updated_at_desc:
        date = reservation_activity_at()
        query = query.add_columns(date.label("updated_at"))
    if before is not None:
        cursor_id = Booking.id if booking_cursor else InspectionRequest.id
        cursor = query.with_only_columns(date, InspectionRequest.id).where(
            cursor_id == before,
        ).correlate(None)
        query = query.where(tuple_(date, InspectionRequest.id) < cursor.scalar_subquery())
    ordering = (date.desc(), InspectionRequest.id.desc())
    return [RequestRecord(*row) for row in await db.execute(query.order_by(*ordering).limit(limit))]
