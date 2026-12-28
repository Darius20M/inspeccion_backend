from base64 import b64decode
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.api.dependencies import Database
from app.modules.auth.repositories.authentication import limit
from app.modules.auth.services.authentication import confirm_current_session, request_ip
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.bookings.schemas.visit import (
    JourneyShareInput, JourneyShareView, PreparationInput, PreparationView, PublicJourneyView,
)
from app.modules.bookings.services import visit
from app.modules.bookings.services.visit_details import evaluator_photo

router = APIRouter(tags=["booking visit"], dependencies=[Depends(auth_ip_budget)])
# Images load without the app key, both on the public page and on the lock screen card.
photos = APIRouter(tags=["booking visit"])


@router.get("/bookings/{booking_id}/journey/shares", response_model=list[JourneyShareView])
async def journey_shares(booking_id: UUID, db: Database, identity: CurrentUser):
    return await visit.list_shares(db, booking_id, identity.user.id)


@router.post("/bookings/{booking_id}/journey/shares", response_model=JourneyShareView)
async def share_journey(booking_id: UUID, data: JourneyShareInput, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    await limit(db, "journey_share", str(actor.id), 30, 3600)
    return await visit.create_share(db, booking_id, actor.id, data.audience)


@router.delete("/bookings/{booking_id}/journey/shares/{share_id}", status_code=204, response_class=Response)
async def revoke_journey_share(booking_id: UUID, share_id: UUID, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    await visit.revoke_share(db, booking_id, share_id, actor.id)
    return Response(status_code=204)


@router.get("/journey-shares/{token}", response_model=PublicJourneyView)
async def shared_journey(token: str, request: Request, response: Response, db: Database, opened: bool = False):
    # An open page asks every 20 seconds and several people may share the same network.
    await limit(db, "journey_share_view_ip", request_ip(request), 600, 900)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return await visit.public_journey(db, token, opened=opened)


@router.get("/bookings/{booking_id}/preparation", response_model=PreparationView)
async def booking_preparation(booking_id: UUID, db: Database, identity: CurrentUser):
    return await visit.preparation_view(db, await visit.customer_visit(db, booking_id, identity.user.id))


@router.put("/bookings/{booking_id}/preparation", response_model=PreparationView)
async def save_booking_preparation(booking_id: UUID, data: PreparationInput, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    await limit(db, "booking_preparation", str(actor.id), 60, 300)
    return await visit.save_preparation(db, booking_id, actor.id, data)


@photos.get("/evaluator-photos/{key}", response_class=Response)
async def signed_evaluator_photo(key: str, request: Request, db: Database):
    await limit(db, "evaluator_photo_ip", request_ip(request), 600, 900)
    photo = await evaluator_photo(db, key)
    if photo is None:
        raise HTTPException(404, detail={"code": "PHOTO_NOT_FOUND"})
    return Response(b64decode(photo), media_type="image/jpeg", headers={
        "Cache-Control": "public, max-age=86400", "X-Content-Type-Options": "nosniff", "Cross-Origin-Resource-Policy": "cross-origin",
    })
