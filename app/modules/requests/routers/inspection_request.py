from uuid import UUID

from fastapi import APIRouter, Depends, Response
from sqlalchemy import and_

from app.api.dependencies import Database
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.bookings.schemas.booking import BookingView
from app.modules.bookings.services.booking import (
    confirm_booking,
    list_eligible_evaluators,
)
from app.modules.catalog.routers.service_type import PageLimit
from app.modules.companies.services.company import company_access
from app.modules.pricing.models.rate import Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.repositories.inspection_request import request_page
from app.modules.requests.schemas.inspection_request import (
    AssignEvaluator,
    CancelRequest,
    CreateRequest,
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


@router.get("/inspection-requests", response_model=list[RequestView])
async def customer_requests(db: Database, identity: CurrentUser, before: UUID | None = None, limit: PageLimit = 30):
    records = await request_page(db, and_(Quote.customer_id == identity.user.id,
                                          InspectionRequest.company_id.is_not(None)), before, limit)
    return [request_view(record) for record in records]


@router.post("/inspection-requests", status_code=201, response_model=RequestView)
async def submit_request(data: CreateRequest, response: Response, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    result, created = await create_request(db, user.id, data.quote_id)
    if not created:
        response.status_code = 200
    return result


@router.get("/inspection-requests/{request_id}", response_model=RequestView)
async def customer_request(request_id: UUID, db: Database, identity: CurrentUser):
    record = await read_request(db, request_id, and_(Quote.customer_id == identity.user.id,
                                                 InspectionRequest.company_id.is_not(None)))
    return request_view(record)


@router.post("/inspection-requests/{request_id}/cancel", response_model=RequestView)
async def customer_cancel_request(
    request_id: UUID, db: Database, identity: CurrentUser, data: CancelRequest | None = None,
):
    user = await confirm_current_session(db, identity)
    record = await read_request(db, request_id, and_(Quote.customer_id == user.id,
                                                 InspectionRequest.company_id.is_not(None)), lock=True)
    return await cancel_request(db, record, user.id, "customer", data.reason if data else None)


@router.get("/companies/{company_id}/inspection-requests", response_model=list[RequestView])
async def company_requests(
    company_id: UUID, db: Database, identity: CurrentUser, before: UUID | None = None, limit: PageLimit = 30,
):
    await company_access(db, company_id, identity.user.id, manage=True)
    records = await request_page(db, InspectionRequest.company_id == company_id, before, limit)
    return [request_view(record) for record in records]


@router.get(COMPANY_REQUEST, response_model=RequestView)
async def company_request(company_id: UUID, request_id: UUID, db: Database, identity: CurrentUser):
    await company_access(db, company_id, identity.user.id, manage=True)
    return request_view(await read_request(db, request_id, InspectionRequest.company_id == company_id))


@router.get(COMPANY_REQUEST + "/eligible-evaluators", response_model=list[EvaluatorView])
async def company_eligible_evaluators(company_id: UUID, request_id: UUID, db: Database, identity: CurrentUser):
    await company_access(db, company_id, identity.user.id, manage=True)
    record = await read_request(db, request_id, InspectionRequest.company_id == company_id)
    return await list_eligible_evaluators(db, record)


@router.post(COMPANY_REQUEST + "/assign", status_code=201, response_model=BookingView)
async def company_assign(
    company_id: UUID, request_id: UUID, data: AssignEvaluator, response: Response, db: Database, identity: CurrentUser,
):
    user = await confirm_current_session(db, identity)
    await company_access(db, company_id, user.id, manage=True, lock=True)
    record = await read_request(db, request_id, InspectionRequest.company_id == company_id, lock=True)
    result, created = await confirm_booking(db, record, data.evaluator_id, user.id)
    if not created:
        response.status_code = 200
    return result


@router.post(COMPANY_REQUEST + "/cancel", response_model=RequestView)
async def company_cancel_request(
    company_id: UUID, request_id: UUID, db: Database, identity: CurrentUser, data: CancelRequest | None = None,
):
    user = await confirm_current_session(db, identity)
    await company_access(db, company_id, user.id, manage=True, lock=True)
    record = await read_request(db, request_id, InspectionRequest.company_id == company_id, lock=True)
    return await cancel_request(db, record, user.id, "company", data.reason if data else None)
