from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response

from app.api.dependencies import Database
from app.core.security import now
from app.integrations.maps.client import driving_route
from app.modules.auth.repositories.authentication import limit
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, require_app_key
from app.modules.bookings.schemas.journey import JourneyFix, JourneyRouteInput, JourneyRouteView, JourneyView
from app.modules.bookings.services.journey import coordinates, publish_fix, read_journey, stop_sharing
from app.modules.bookings.services.presence import nearby_presence, publish_presence, remove_presence
from app.modules.checkout.schemas.checkout import SearchInput
from app.modules.eligibility.schemas.coverage import Coordinates
from app.modules.pricing.services.quote import great_circle_meters

router = APIRouter(tags=["booking journey"], dependencies=[Depends(require_app_key)])


@router.put("/me/evaluator-presence", status_code=204)
async def evaluator_presence(data: JourneyFix, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    await limit(db, "evaluator_presence", str(actor.id), 12, 60)
    await publish_presence(db, actor.id, data)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.delete("/me/evaluator-presence", status_code=204)
async def evaluator_offline(db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    await remove_presence(db, actor.id)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.post("/checkout-availability", response_model=list[Coordinates])
async def checkout_availability(data: SearchInput, db: Database, identity: CurrentUser):
    await limit(db, "checkout_availability", str(identity.user.id), 10, 60)
    return await nearby_presence(db, identity.user.id, data)


@router.get("/bookings/{booking_id}/journey", response_model=JourneyView)
async def journey_state(booking_id: UUID, db: Database, identity: CurrentUser):
    journey = await read_journey(db, booking_id, identity.user.id)
    return journey.view(now())


@router.put("/bookings/{booking_id}/journey/location", response_model=JourneyView)
async def journey_location(booking_id: UUID, data: JourneyFix, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    await limit(db, "journey_fix", str(actor.id), 30, 60)
    return await publish_fix(db, await read_journey(db, booking_id, actor.id, lock=True), data)


@router.delete("/bookings/{booking_id}/journey/location", status_code=204)
async def journey_stop(booking_id: UUID, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    stop_sharing(await read_journey(db, booking_id, actor.id, lock=True))
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.post("/bookings/{booking_id}/journey/route", response_model=JourneyRouteView)
async def journey_route(booking_id: UUID, data: JourneyRouteInput, db: Database, identity: CurrentUser):
    journey = await read_journey(db, booking_id, identity.user.id)
    at = now()
    if not journey.sharing_open(at) or journey.destination is None:
        raise HTTPException(409, detail={"code": "JOURNEY_NOT_ACTIVE"})
    if journey.home:
        origin = journey.fresh_position(at)
    else:
        if not journey.customer:
            raise HTTPException(404, detail={"code": "BOOKING_NOT_FOUND"})
        origin = (data.origin.latitude, data.origin.longitude) if data.origin else None
    destination = journey.destination
    if origin is None:
        raise HTTPException(409, detail={"code": "JOURNEY_POSITION_UNAVAILABLE"})
    if great_circle_meters(origin, destination) > 200_000:
        raise HTTPException(422, detail={"code": "JOURNEY_FIX_TOO_FAR"})
    await limit(db, "journey_route", str(identity.user.id), 20, 60)
    await db.commit()
    route = await driving_route(origin, destination)
    return JourneyRouteView(distance_meters=route.distance_meters, duration_seconds=route.duration_seconds,
                            points=[coordinates(point) for point in route.points])
