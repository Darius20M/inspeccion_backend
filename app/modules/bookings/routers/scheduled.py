from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from app.api.dependencies import Database
from app.core.security import now
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.bookings.models.scheduled import ScheduledRequest
from app.modules.bookings.schemas.scheduled import ScheduledCreate, ScheduledDecision, ScheduledSlot, ScheduledView
from app.modules.bookings.services import scheduled
from app.modules.catalog.routers.service_type import PageLimit
from app.modules.platform.settings import ensure_module, require_module
from app.modules.pricing.services.quote import require_customer
from app.modules.providers.services.provider import require_independent
from app.modules.requests.schemas.inspection_request import CancelRequest

router = APIRouter(tags=["scheduled requests"], dependencies=[Depends(auth_ip_budget)])


@router.get("/me/scheduled-requests", response_model=list[ScheduledView])
async def own_requests(db: Database, identity: CurrentUser, after: UUID | None = None, limit: PageLimit = 30,
                       starts_at_desc: bool = False, updated_at_desc: bool = False):
    actor = identity.user.id
    await require_customer(db, actor)
    return await scheduled.page(db, ScheduledRequest.customer_id == actor, actor, after, limit, starts_at_desc=starts_at_desc,
                                updated_at_desc=updated_at_desc)


@router.post("/me/scheduled-requests", response_model=ScheduledView, status_code=201, dependencies=[Depends(require_module("customer_booking"))])
async def publish_request(data: ScheduledCreate, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    return await scheduled.publish(db, user.id, data)


@router.get("/me/scheduled-requests/{request_id}", response_model=ScheduledView)
async def own_request(request_id: UUID, db: Database, identity: CurrentUser):
    row = await scheduled.fetch_row(db, request_id)
    if row.customer_id != identity.user.id:
        raise HTTPException(404, detail={"code": "SCHEDULED_REQUEST_NOT_FOUND"})
    return await scheduled.view(db, request_id, identity.user.id)


@router.patch("/me/scheduled-requests/{request_id}", response_model=ScheduledView)
async def edit_request(request_id: UUID, data: ScheduledSlot, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    return await scheduled.edit(db, request_id, user.id, data)


@router.post("/me/scheduled-requests/{request_id}/cancel", response_model=ScheduledView)
async def customer_cancel(request_id: UUID, db: Database, identity: CurrentUser, data: CancelRequest | None = None):
    user = await confirm_current_session(db, identity)
    return await scheduled.cancel(db, request_id, user.id, True, data.reason if data else None)


@router.post("/me/scheduled-requests/{request_id}/confirm-evaluator", response_model=ScheduledView)
async def confirm_evaluator(request_id: UUID, data: ScheduledDecision, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    return await scheduled.customer_decision(db, request_id, user.id, data.proposal_id, confirm=True)


@router.post("/me/scheduled-requests/{request_id}/decline-evaluator", response_model=ScheduledView)
async def decline_evaluator(request_id: UUID, data: ScheduledDecision, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    return await scheduled.customer_decision(db, request_id, user.id, data.proposal_id, confirm=False)


@router.get("/evaluator/scheduled-requests", response_model=list[ScheduledView])
async def evaluator_requests(
    db: Database, identity: CurrentUser, assigned: bool = False, pending: bool = False,
    after: UUID | None = None, limit: PageLimit = 30,
):
    actor = identity.user.id
    if assigned and pending:
        raise HTTPException(422, detail={"code": "INVALID_INPUT"})
    if assigned or pending:
        await require_independent(db, actor)
        scope = ScheduledRequest.evaluator_id == actor
        if pending:
            scope &= (ScheduledRequest.booking_id.is_(None) & ScheduledRequest.proposed_quote_id.is_not(None)
                      & ScheduledRequest.cancelled_by.is_(None) & (ScheduledRequest.starts_at > now()))
        else:
            scope &= ScheduledRequest.booking_id.is_not(None)
        return await scheduled.page(db, scope, actor, after, limit)
    await ensure_module(db, "evaluator_agenda")
    scope, provider = await scheduled.open_scope(db, actor)
    return await scheduled.page(db, scope, actor, after, limit, preview_provider=provider)


@router.post("/evaluator/scheduled-requests/{request_id}/accept", response_model=ScheduledView, dependencies=[Depends(require_module("evaluator_agenda"))])
async def evaluator_accept(request_id: UUID, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    return await scheduled.accept(db, request_id, user.id)


@router.post("/evaluator/scheduled-requests/{request_id}/cancel", response_model=ScheduledView)
async def evaluator_cancel(request_id: UUID, db: Database, identity: CurrentUser, data: CancelRequest | None = None):
    user = await confirm_current_session(db, identity)
    return await scheduled.cancel(db, request_id, user.id, False, data.reason if data else None)


@router.post("/evaluator/scheduled-requests/{request_id}/withdraw", response_model=ScheduledView)
async def evaluator_withdraw(request_id: UUID, data: ScheduledDecision, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    return await scheduled.withdraw(db, request_id, user.id, data.proposal_id)
