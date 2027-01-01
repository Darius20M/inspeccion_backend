from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import and_, or_

from app.api.dependencies import Database
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.schemas.booking import BookingView
from app.modules.bookings.services.booking import (
    confirm_booking,
    list_eligible_evaluators,
    reassign_booking,
)
from app.modules.catalog.routers.service_type import PageLimit
from app.modules.checkout.repositories.activity_vehicles import activity_vehicles
from app.modules.checkout.repositories.customer_confirmation import awaiting_customer_confirmation
from app.modules.companies.services.company import company_access
from app.modules.memberships.permissions import granted
from app.modules.platform.settings import require_module
from app.modules.pricing.models.rate import Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.repositories.company import company_request_views
from app.modules.requests.repositories.company_payments import company_payments
from app.modules.requests.repositories.company_reviews import company_reviews
from app.modules.requests.repositories.company_summary import company_summary
from app.modules.requests.repositories.inspection_request import request_page
from app.modules.requests.schemas.inspection_request import (
    AssignEvaluator,
    CancelRequest,
    CompanyPayments,
    CompanyRequestView,
    CompanyReviews,
    CompanySummary,
    CreateRequest,
    CustomerRequestView,
    EvaluatorView,
    RequestView,
)
from app.modules.requests.services.inspection_request import (
    cancel_request,
    create_request,
    read_request,
    request_view,
)

router = APIRouter(tags=["inspection requests"], dependencies=[Depends(auth_ip_budget)])
COMPANY_REQUEST = "/companies/{company_id}/inspection-requests/{request_id}"


@router.get("/inspection-requests", response_model=list[CustomerRequestView], response_model_exclude_unset=True)
async def customer_requests(db: Database, identity: CurrentUser, before: UUID | None = None, limit: PageLimit = 30,
                            starts_at_desc: bool = False, updated_at_desc: bool = False):
    records = await request_page(db, and_(Quote.customer_id == identity.user.id,
                                          InspectionRequest.company_id.is_not(None)), before, limit, starts_at_desc=starts_at_desc,
                                 updated_at_desc=updated_at_desc)
    vehicles = await activity_vehicles(db, (record.quote.id for record in records))
    return [{**request_view(record).model_dump(), **vehicles.get(record.quote.id, {}),
             **({"updated_at": record.updated_at} if record.updated_at is not None else {})} for record in records]


@router.post("/inspection-requests", status_code=201, response_model=RequestView, dependencies=[Depends(require_module("customer_booking"))])
async def submit_request(data: CreateRequest, response: Response, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    result, created = await create_request(db, user.id, data.quote_id)
    if not created:
        response.status_code = 200
    return result


@router.get("/inspection-requests/{request_id}", response_model=CustomerRequestView, response_model_exclude_unset=True)
async def customer_request(request_id: UUID, db: Database, identity: CurrentUser):
    booked = and_(Booking.id.is_not(None), ~awaiting_customer_confirmation(InspectionRequest.id))
    record = await read_request(db, request_id, and_(Quote.customer_id == identity.user.id,
        or_(InspectionRequest.company_id.is_not(None), booked),
    ))
    vehicles = await activity_vehicles(db, [record.quote.id])
    return {**request_view(record).model_dump(), **vehicles.get(record.quote.id, {})}


@router.post("/inspection-requests/{request_id}/cancel", response_model=RequestView)
async def customer_cancel_request(
    request_id: UUID, db: Database, identity: CurrentUser, data: CancelRequest | None = None,
):
    user = await confirm_current_session(db, identity)
    record = await read_request(db, request_id, and_(Quote.customer_id == user.id,
                                                 InspectionRequest.company_id.is_not(None)), lock=True)
    return await cancel_request(db, record, user.id, "customer", data.reason if data else None)


@router.get("/companies/{company_id}/inspection-requests", response_model=list[CompanyRequestView])
async def company_requests(
    company_id: UUID, db: Database, identity: CurrentUser, before: UUID | None = None, limit: PageLimit = 30,
):
    _, member = await company_access(db, company_id, identity.user.id, permission="view")
    records = await request_page(db, InspectionRequest.company_id == company_id, before, limit)
    views = await company_request_views(db, records)
    if "payments" not in granted(member):
        for view in views:
            view.income_minor = None
    return views


@router.get("/companies/{company_id}/summary", response_model=CompanySummary)
async def read_company_summary(company_id: UUID, db: Database, identity: CurrentUser):
    _, member = await company_access(db, company_id, identity.user.id, manage=True)
    summary = await company_summary(db, company_id)
    if "payments" not in granted(member):
        summary.income_this_week_minor, summary.income_by_day_minor = 0, [0] * 7
    return summary


@router.get("/companies/{company_id}/payments", response_model=CompanyPayments)
async def read_company_payments(company_id: UUID, db: Database, identity: CurrentUser,
                                week: Annotated[date | None, Query(ge=date(2020, 1, 1), le=date(2100, 1, 1))] = None):
    await company_access(db, company_id, identity.user.id, permission="payments")
    return await company_payments(db, company_id, week)


@router.get("/companies/{company_id}/reviews", response_model=CompanyReviews)
async def read_company_reviews(company_id: UUID, db: Database, identity: CurrentUser, evaluator_id: UUID | None = None,
                               before: UUID | None = None, limit: PageLimit = 30):
    await company_access(db, company_id, identity.user.id, manage=True)
    return await company_reviews(db, company_id, evaluator_id, before, limit)


@router.get(COMPANY_REQUEST, response_model=RequestView)
async def company_request(company_id: UUID, request_id: UUID, db: Database, identity: CurrentUser):
    await company_access(db, company_id, identity.user.id, permission="view")
    return request_view(await read_request(db, request_id, InspectionRequest.company_id == company_id))


@router.get(COMPANY_REQUEST + "/eligible-evaluators", response_model=list[EvaluatorView])
async def company_eligible_evaluators(company_id: UUID, request_id: UUID, db: Database, identity: CurrentUser):
    await company_access(db, company_id, identity.user.id, permission="assign")
    record = await read_request(db, request_id, InspectionRequest.company_id == company_id)
    return await list_eligible_evaluators(db, record)


@router.post(COMPANY_REQUEST + "/assign", status_code=201, response_model=BookingView)
async def company_assign(
    company_id: UUID, request_id: UUID, data: AssignEvaluator, response: Response, db: Database, identity: CurrentUser,
):
    user = await confirm_current_session(db, identity)
    await company_access(db, company_id, user.id, permission="assign", lock=True)
    record = await read_request(db, request_id, InspectionRequest.company_id == company_id, lock=True, lock_customer=True)
    if record.request.status == "confirmed":
        response.status_code = 200
        return await reassign_booking(db, record, data.evaluator_id, user.id)
    result, created = await confirm_booking(db, record, data.evaluator_id, user.id)
    if not created:
        response.status_code = 200
    return result


@router.post(COMPANY_REQUEST + "/cancel", response_model=RequestView)
async def company_cancel_request(
    company_id: UUID, request_id: UUID, db: Database, identity: CurrentUser, data: CancelRequest | None = None,
):
    user = await confirm_current_session(db, identity)
    await company_access(db, company_id, user.id, permission="cancel", lock=True)
    record = await read_request(db, request_id, InspectionRequest.company_id == company_id, lock=True)
    return await cancel_request(db, record, user.id, "company", data.reason if data else None)
