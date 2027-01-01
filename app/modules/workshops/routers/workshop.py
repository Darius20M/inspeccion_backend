from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.dialects.postgresql import insert

from app.api.dependencies import Database
from app.core.security import now
from app.modules.auth.repositories.authentication import limit
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.eligibility.schemas.coverage import Coordinates
from app.modules.inspections.models.inspection import Inspection
from app.modules.inspections.routers.care import owner
from app.modules.workshops.models.workshop import WorkshopWatch
from app.modules.workshops.schemas.workshop import (
    FinishInput,
    MessageInput,
    MessageView,
    RequestInput,
    RequestView,
    VisitDay,
    VisitInput,
    WorkshopDirectory,
    WorkshopProfile,
)
from app.modules.workshops.services import directory, requests

router = APIRouter(tags=["workshops"], dependencies=[Depends(auth_ip_budget)])
images = APIRouter(tags=["workshops"])
INSPECTION = "/inspections/{inspection_id}"
REQUEST = "/workshop-requests/{request_id}"


def near(latitude: Annotated[float | None, Query(ge=-90, le=90, allow_inf_nan=False)] = None,
         longitude: Annotated[float | None, Query(ge=-180, le=180, allow_inf_nan=False)] = None) -> Coordinates | None:
    if (latitude is None) != (longitude is None):
        raise HTTPException(422, detail={"code": "LOCATION_INCOMPLETE"})
    return Coordinates(latitude=latitude, longitude=longitude) if latitude is not None else None


Near = Annotated[Coordinates | None, Depends(near)]


async def customer(db: Database, identity: CurrentUser) -> UUID:
    return (await confirm_current_session(db, identity)).id


Customer = Annotated[UUID, Depends(customer)]


@images.get("/workshop-images/{image_id}")
async def workshop_image(image_id: UUID, db: Database):
    return Response(await directory.image_bytes(db, image_id), media_type="image/jpeg",
                    headers={"Cache-Control": "public, max-age=604800, immutable", "X-Content-Type-Options": "nosniff"})


@router.get(INSPECTION + "/workshops", response_model=WorkshopDirectory)
async def nearby_workshops(inspection_id: UUID, place: Near, db: Database, identity: CurrentUser):
    actor, inspection = await owner(db, identity, inspection_id)
    return await directory.directory(db, inspection, actor.id, place)


@router.get(INSPECTION + "/workshops/{workshop_id}", response_model=WorkshopProfile)
async def workshop_profile(inspection_id: UUID, workshop_id: UUID, place: Near, db: Database, identity: CurrentUser):
    _, inspection = await owner(db, identity, inspection_id)
    return await directory.profile(db, workshop_id, inspection, place)


@router.put(INSPECTION + "/workshop-watch", status_code=204)
async def watch_zone(inspection_id: UUID, data: Coordinates, db: Database, identity: CurrentUser):
    actor, inspection = await owner(db, identity, inspection_id, write=True)
    values = {"booking_id": inspection.booking_id, "latitude": data.latitude, "longitude": data.longitude, "created_at": now()}
    await db.execute(insert(WorkshopWatch).values(user_id=actor.id, **values).on_conflict_do_update(
        index_elements=[WorkshopWatch.user_id], set_=values))


@router.post(INSPECTION + "/workshop-requests", status_code=201, response_model=RequestView)
async def ask_for_quotes(inspection_id: UUID, data: RequestInput, db: Database, identity: CurrentUser):
    actor, inspection = await owner(db, identity, inspection_id, write=True)
    await limit(db, "workshop_request", str(actor.id), 10, 3600)
    return await requests.request_view(db, await requests.create_request(db, inspection, actor.id, data))


@router.get(REQUEST, response_model=RequestView)
async def read_request(request_id: UUID, db: Database, identity: CurrentUser):
    return await requests.request_view(db, await requests.own_request(db, request_id, identity.user.id))


@router.post(REQUEST + "/cancel", response_model=RequestView)
async def cancel_request(request_id: UUID, db: Database, actor: Customer):
    request = await requests.own_request(db, request_id, actor, lock=True)
    await requests.cancel_request(db, request, actor)
    return await requests.request_view(db, request)


@router.get(REQUEST + "/visit-days", response_model=list[VisitDay])
async def visit_days(request_id: UUID, quote_id: UUID, db: Database, identity: CurrentUser):
    request = await requests.own_request(db, request_id, identity.user.id)
    _, workshop = await requests.bookable(db, request, quote_id)
    return requests.visit_days(workshop)


@router.put(REQUEST + "/visit", response_model=RequestView)
async def book_visit(request_id: UUID, data: VisitInput, db: Database, actor: Customer):
    request = await requests.own_request(db, request_id, actor, lock=True)
    await requests.book_visit(db, request, actor, data)
    return await requests.request_view(db, request)


@router.delete(REQUEST + "/visit", response_model=RequestView)
async def cancel_visit(request_id: UUID, db: Database, actor: Customer):
    request = await requests.own_request(db, request_id, actor, lock=True)
    await requests.cancel_visit(db, request, actor)
    return await requests.request_view(db, request)


@router.post(REQUEST + "/finish", response_model=RequestView)
async def finish_repair(request_id: UUID, data: FinishInput, db: Database, actor: Customer):
    request = await requests.own_request(db, request_id, actor)
    # The care plan is written under the inspection's lock everywhere else.
    await db.get_one(Inspection, request.inspection_id, with_for_update=True)
    request = await requests.own_request(db, request_id, actor, lock=True)
    await requests.finish(db, request, actor, data)
    return await requests.request_view(db, request)


@router.get("/workshop-quotes/{quote_id}/messages", response_model=list[MessageView])
async def read_messages(quote_id: UUID, db: Database, identity: CurrentUser):
    quote, _ = await requests.own_quote(db, quote_id, identity.user.id)
    rows = await requests.messages(db, quote)
    received = [row.created_at for row in rows if not row.from_customer]
    # Up to the last one shown, so one that arrives meanwhile stays unread.
    if received and (quote.customer_read_at is None or quote.customer_read_at < max(received)):
        quote.customer_read_at = max(received)
    return rows


@router.post("/workshop-quotes/{quote_id}/messages", status_code=201, response_model=MessageView)
async def write_message(quote_id: UUID, data: MessageInput, db: Database, actor: Customer):
    await limit(db, "workshop_message", str(actor), 30, 60)
    quote, request = await requests.own_quote(db, quote_id, actor)
    row = await requests.write_message(db, quote, request, data, from_customer=True)
    return (await requests.message_views(db, quote, [row]))[0]


@router.get("/workshop-quotes/{quote_id}/messages/{message_id}/photo")
async def read_message_photo(quote_id: UUID, message_id: UUID, db: Database, identity: CurrentUser) -> dict[str, str]:
    quote, _ = await requests.own_quote(db, quote_id, identity.user.id)
    return await requests.message_photo(db, quote.id, message_id)
