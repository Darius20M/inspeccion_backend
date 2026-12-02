from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from app.api.dependencies import Database
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.bookings.models.scheduled import ScheduledRequest
from app.modules.bookings.schemas.scheduled import ScheduledCreate, ScheduledSlot, ScheduledView
from app.modules.bookings.services import scheduled
from app.modules.catalog.routers.service_type import PageLimit
from app.modules.pricing.services.quote import require_customer
from app.modules.requests.schemas.inspection_request import CancelRequest

router = APIRouter(tags=["scheduled requests"], dependencies=[Depends(auth_ip_budget)])


@router.get("/me/scheduled-requests", response_model=list[ScheduledView])
async def own_requests(db: Database, identity: CurrentUser, after: UUID | None = None, limit: PageLimit = 30):
    actor = identity.user.id
    await require_customer(db, actor)
    return await scheduled.page(db, ScheduledRequest.customer_id == actor, actor, after, limit)


@router.post("/me/scheduled-requests", response_model=ScheduledView, status_code=201)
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


@router.get("/evaluator/scheduled-requests", response_model=list[ScheduledView])
async def evaluator_requests(
    db: Database, identity: CurrentUser, assigned: bool = False, after: UUID | None = None, limit: PageLimit = 30,
):
    actor = identity.user.id
    scope = ScheduledRequest.evaluator_id == actor if assigned else await scheduled.open_scope(db, actor)
    return await scheduled.page(db, scope, actor, after, limit)


@router.post("/evaluator/scheduled-requests/{request_id}/accept", response_model=ScheduledView)
async def evaluator_accept(request_id: UUID, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    return await scheduled.accept(db, request_id, user.id)


@router.post("/evaluator/scheduled-requests/{request_id}/cancel", response_model=ScheduledView)
async def evaluator_cancel(request_id: UUID, db: Database, identity: CurrentUser, data: CancelRequest | None = None):
    user = await confirm_current_session(db, identity)
    return await scheduled.cancel(db, request_id, user.id, False, data.reason if data else None)
