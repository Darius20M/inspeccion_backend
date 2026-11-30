from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import and_, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.bookings.models.booking import Booking
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.companies.models.company import Company
from app.modules.evaluators.models.evaluator import EvaluatorProfile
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


def request_records():
    return (
        select(InspectionRequest, Quote, ProviderRate, Booking, CalendarBlock)
        .join(Quote, Quote.id == InspectionRequest.quote_id)
        .join(ProviderRate, ProviderRate.id == Quote.rate_id)
        .outerjoin(Booking, Booking.request_id == InspectionRequest.id)
        .outerjoin(CalendarBlock, CalendarBlock.id == Booking.calendar_block_id)
    )


def booking_access(user_id: UUID):
    approved = select(EvaluatorProfile.user_id).where(
        EvaluatorProfile.user_id == user_id, EvaluatorProfile.status == "approved",
    ).exists()
    member = select(CompanyMembership.company_id).join(Company).where(
        CompanyMembership.company_id == InspectionRequest.company_id,
        CompanyMembership.user_id == user_id, CompanyMembership.active.is_(True),
        Company.status == "approved",
        or_(
            CompanyMembership.role.in_(SHOP_MANAGERS),
            and_(CompanyMembership.role == "EVALUATOR", CalendarBlock.evaluator_id == user_id,
                 InspectionRequest.status == "confirmed", approved),
        ),
    ).correlate(InspectionRequest, CalendarBlock).exists()
    global_evaluator = select(UserRole.user_id).where(
        UserRole.user_id == user_id, UserRole.role == "EVALUATOR", UserRole.status == "active",
    ).exists()
    independent = and_(
        InspectionRequest.company_id.is_(None), CalendarBlock.evaluator_id == user_id,
        InspectionRequest.status == "confirmed", approved, global_evaluator,
    )
    return or_(Quote.customer_id == user_id, member, independent)


async def request_page(
    db: AsyncSession, scope, before: UUID | None, limit: int, *, booking_cursor: bool = False,
) -> list[RequestRecord]:
    query = request_records().where(scope)
    if before is not None:
        cursor_id = Booking.id if booking_cursor else InspectionRequest.id
        cursor = query.with_only_columns(InspectionRequest.created_at, InspectionRequest.id).where(
            cursor_id == before,
        ).correlate(None)
        query = query.where(tuple_(InspectionRequest.created_at, InspectionRequest.id) < cursor.scalar_subquery())
    ordering = (InspectionRequest.created_at.desc(), InspectionRequest.id.desc())
    return [RequestRecord(*row) for row in await db.execute(query.order_by(*ordering).limit(limit))]
