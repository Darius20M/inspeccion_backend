from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Response

from app.api.dependencies import Database
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.catalog.routers.service_type import PageLimit
from app.modules.platform.settings import require_module
from app.modules.requests.schemas.independent import IndependentCreate, IndependentView
from app.modules.requests.schemas.inspection_request import CancelRequest
from app.modules.requests.services.independent import (
    cancel_independent,
    create_independent,
    independent_view,
    owned_independent,
    page_independent,
)

router = APIRouter(prefix="/independent-requests", tags=["independent requests"], dependencies=[Depends(auth_ip_budget)])
IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=128,
                                       pattern=r"^[A-Za-z0-9_.:-]+$")]


@router.post("", status_code=201, response_model=IndependentView, dependencies=[Depends(require_module("customer_booking"))])
async def submit_independent_request(
    data: IndependentCreate, key: IdempotencyKey, response: Response, db: Database, identity: CurrentUser,
):
    user = await confirm_current_session(db, identity)
    result, created = await create_independent(db, user.id, key, data)
    if not created:
        response.status_code = 200
    return result


@router.get("", response_model=list[IndependentView])
async def independent_requests(db: Database, identity: CurrentUser, before: UUID | None = None, limit: PageLimit = 30):
    return await page_independent(db, identity.user.id, before, limit)


@router.get("/{request_id}", response_model=IndependentView)
async def independent_request(request_id: UUID, db: Database, identity: CurrentUser):
    return independent_view(*await owned_independent(db, identity.user.id, request_id))


@router.post("/{request_id}/cancel", response_model=IndependentView)
async def cancel_independent_request(
    request_id: UUID, db: Database, identity: CurrentUser, data: CancelRequest | None = None,
):
    user = await confirm_current_session(db, identity)
    return await cancel_independent(db, user.id, request_id, data.reason if data else None)
