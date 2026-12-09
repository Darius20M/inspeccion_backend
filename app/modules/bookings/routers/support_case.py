from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import func, select, tuple_
from sqlalchemy.dialects.postgresql import insert

from app.api.dependencies import Database
from app.core.security import now
from app.modules.auth.repositories.authentication import audit
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, PlatformAdmin, auth_ip_budget
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.support_case import BookingSupportCase
from app.modules.bookings.schemas.support_case import (
    AdminSupportCasePage, AdminSupportCaseView, SupportCaseInput, SupportCaseView, SupportResponse,
)
from app.modules.catalog.models.service_type import ServiceType
from app.modules.catalog.routers.service_type import PageLimit
from app.modules.checkout.repositories.customer_confirmation import awaiting_customer_confirmation
from app.modules.pricing.models.rate import ProviderRate, Quote
from app.modules.pricing.services.quote import require_customer
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.repositories.inspection_request import request_records

router = APIRouter(tags=["booking support"], dependencies=[Depends(auth_ip_budget)])


def case_order():
    return BookingSupportCase.created_at.desc(), BookingSupportCase.id.desc()


async def require_owned_booking(db: Database, booking_id: UUID, customer: UUID) -> None:
    await require_customer(db, customer)
    query = request_records().with_only_columns(Booking.id).where(
        Booking.id == booking_id, Quote.customer_id == customer, ~awaiting_customer_confirmation(InspectionRequest.id),
    )
    if await db.scalar(query) is None:
        raise HTTPException(404, detail={"code": "BOOKING_NOT_FOUND"})


@router.get("/bookings/{booking_id}/support-cases", response_model=list[SupportCaseView])
async def booking_support_cases(booking_id: UUID, db: Database, identity: CurrentUser,
                                before: UUID | None = None, limit: PageLimit = 20):
    await require_owned_booking(db, booking_id, identity.user.id)
    query = select(BookingSupportCase).where(BookingSupportCase.booking_id == booking_id)
    if before is not None:
        cursor = await db.get(BookingSupportCase, before)
        if cursor is None or cursor.booking_id != booking_id:
            return []
        query = query.where(tuple_(BookingSupportCase.created_at, BookingSupportCase.id) < (cursor.created_at, cursor.id))
    return (await db.scalars(query.order_by(*case_order()).limit(limit))).all()


@router.post("/bookings/{booking_id}/support-cases", status_code=201, response_model=SupportCaseView,
             responses={200: {"description": "Previously created with the same values"}})
async def create_booking_support_case(booking_id: UUID, data: SupportCaseInput, db: Database,
                                      identity: CurrentUser, response: Response):
    actor = await confirm_current_session(db, identity)
    await require_owned_booking(db, booking_id, actor.id)
    query = (insert(BookingSupportCase).values(**data.model_dump(), booking_id=booking_id, created_at=now())
             .on_conflict_do_nothing(index_elements=[BookingSupportCase.id]).returning(BookingSupportCase))
    created = await db.scalar(query)
    if created is not None:
        audit(db, "booking_support_created", actor.id, created.id)
        return created
    previous = await db.get_one(BookingSupportCase, data.id)
    if (previous.booking_id, previous.category, previous.description) != (booking_id, data.category, data.description):
        raise HTTPException(409, detail={"code": "BOOKING_SUPPORT_REQUEST_CONFLICT"})
    response.status_code = 200
    return previous


@router.get("/admin/booking-support-cases", response_model=AdminSupportCasePage)
async def admin_booking_support_cases(db: Database, identity: PlatformAdmin, status: Literal["open", "resolved"] | None = None,
                                      offset: Annotated[int, Query(ge=0, le=100_000)] = 0, limit: PageLimit = 20):
    query = (
        select(BookingSupportCase, Quote.starts_at, ServiceType.name, InspectionRequest.status, Booking.evaluator_name)
        .join(Booking, Booking.id == BookingSupportCase.booking_id)
        .join(InspectionRequest, InspectionRequest.id == Booking.request_id)
        .join(Quote, Quote.id == InspectionRequest.quote_id)
        .join(ProviderRate, ProviderRate.id == Quote.rate_id)
        .join(ServiceType, ServiceType.id == ProviderRate.service_type_id)
    )
    if status is not None:
        query = query.where(BookingSupportCase.resolved_at.is_(None) if status == "open" else BookingSupportCase.resolved_at.is_not(None))
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = (await db.execute(query.order_by(*case_order()).offset(offset).limit(limit))).all()
    return {"total": total, "items": [AdminSupportCaseView(
        id=case.id, booking_id=case.booking_id, category=case.category, description=case.description,
        created_at=case.created_at, resolved_at=case.resolved_at, response=case.response,
        booked_for=booked_for, service_name=service, booking_status=state, evaluator_name=evaluator,
    ) for case, booked_for, service, state, evaluator in rows]}


@router.put("/admin/booking-support-cases/{case_id}/response", response_model=SupportCaseView)
async def resolve_booking_support_case(case_id: UUID, data: SupportResponse, db: Database, identity: PlatformAdmin):
    actor = await confirm_current_session(db, identity)
    case = await db.get(BookingSupportCase, case_id, with_for_update=True)
    if case is None:
        raise HTTPException(404, detail={"code": "BOOKING_SUPPORT_NOT_FOUND"})
    if case.resolved_at is not None:
        if case.response != data.response:
            raise HTTPException(409, detail={"code": "BOOKING_SUPPORT_ALREADY_RESOLVED"})
        return case
    case.response = data.response
    case.resolved_at = now()
    audit(db, "booking_support_resolved", actor.id, case.id)
    return case
