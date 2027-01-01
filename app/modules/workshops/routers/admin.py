"""The platform watches over the workshops: it never edits their data, quotes or writes in their name."""
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select

from app.api.dependencies import Database
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import PlatformAdmin, auth_ip_budget
from app.modules.workshops.models.workshop import Workshop
from app.modules.workshops.schemas.workshop import AdminQuoteView, WorkshopAdminView, WorkshopStatusInput
from app.modules.workshops.services import operations, requests

router = APIRouter(prefix="/admin", tags=["workshop administration"], dependencies=[Depends(auth_ip_budget)])
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=100_000)]
WORKSHOP = "/workshops/{workshop_id}"
QUOTE = "/workshop-quotes/{quote_id}"


async def acting_admin(db: Database, identity: PlatformAdmin) -> UUID:
    return (await confirm_current_session(db, identity)).id


Admin = Annotated[UUID, Depends(acting_admin)]


@router.get("/workshops", response_model=list[WorkshopAdminView])
async def list_workshops(db: Database, _: PlatformAdmin, offset: Offset = 0, limit: Limit = 50):
    rows = list(await db.scalars(select(Workshop).order_by(func.lower(Workshop.name), Workshop.id).offset(offset).limit(limit)))
    return [await operations.admin_view(db, row) for row in rows]


@router.put(WORKSHOP + "/status", response_model=WorkshopAdminView)
async def set_workshop_status(workshop_id: UUID, data: WorkshopStatusInput, db: Database, actor: Admin):
    return await operations.admin_view(db, await operations.set_active(db, actor, workshop_id, data.active, data.reason))


@router.get("/workshop-quotes", response_model=list[AdminQuoteView])
async def list_quotes(db: Database, _: PlatformAdmin, workshop_id: UUID | None = None, offset: Offset = 0, limit: Limit = 50,
                      state: Literal["waiting", "answered", "booked"] | None = None, id: UUID | None = None):
    return await operations.list_quotes(db, workshop_id, limit, offset, state=state, quote_id=id)


@router.get(QUOTE + "/messages/{message_id}/photo")
async def customer_message_photo(quote_id: UUID, message_id: UUID, db: Database, _: PlatformAdmin) -> dict[str, str]:
    return await requests.message_photo(db, quote_id, message_id)
