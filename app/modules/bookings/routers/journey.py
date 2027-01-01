from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.security import HTTPAuthorizationCredentials

from app.api.dependencies import Database
from app.core.security import now
from app.integrations.maps.client import driving_route
from app.modules.auth.repositories.authentication import limit
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, bearer, require_app_key
from app.modules.bookings.models.journey import BookingJourney, BookingMessage
from app.modules.bookings.schemas.journey import (
    BookingCancellation, ChatMessageCreate, ChatMessageRead, ChatMessageView, JourneyFix, JourneyRouteInput, JourneyRouteView,
    JourneyTrackingState, JourneyTrackingToken, JourneyView,
)
from app.modules.bookings.services.journey import Journey, coordinates, publish_fix, read_journey, record_arrival, require_nearby, stop_sharing
from app.modules.bookings.services.journey_tracking import issue_tracking_token, tracking_evaluator
from app.modules.bookings.services.visit import market_timezone
from app.modules.bookings.services.visit_details import evaluator_card, meeting_address
from app.modules.bookings.services.presence import nearby_presence, publish_presence, remove_presence
from app.modules.checkout.schemas.checkout import CancellationPreview, SearchInput
from app.modules.checkout.models.checkout import CheckoutQuote
from app.modules.checkout.services import cancellation
from app.modules.checkout.services.fulfillment import replace_live_assignment
from app.modules.companies.services.alerts import alert_managers
from app.modules.companies.services.chat import ChatBooking, latest_messages, message_photo, message_views, save_message
from app.modules.eligibility.schemas.coverage import Coordinates
from app.modules.pricing.services.quote import great_circle_meters
from app.modules.requests.services.inspection_request import cancel_inspection
from app.modules.payments.services import payment as payments
from app.modules.payments.models.payment import Payment
from app.modules.notifications.services.push import enqueue_push, journey_push
from app.modules.rewards.services.coupons import booking_coupon
from sqlalchemy import select, text, tuple_, update

router = APIRouter(tags=["booking journey"], dependencies=[Depends(require_app_key)])


def conversation(journey: Journey) -> ChatBooking:
    record = journey.record
    return ChatBooking(record.booking.id, record.request.company_id, record.quote.customer_id, record.block.evaluator_id, True)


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
    journey = await read_journey(db, booking_id, identity.user.id, include_progress=True)
    view = journey.view(now())
    if journey.customer:
        evaluator = await evaluator_card(db, journey.record.block.evaluator_id)
        view.evaluator_rating, view.evaluator_photo_url = evaluator.rating, evaluator.photo
        view.scheduled = not journey.immediate
        view.total_minor = max(0, view.total_minor - await booking_coupon(db, journey.record.request.id)) if view.total_minor else view.total_minor
        view.timezone = await market_timezone(db, journey)
        if journey.home:
            view.meeting_address = await meeting_address(db, journey.record.request.id)
    return view


@router.put("/bookings/{booking_id}/journey/location", response_model=JourneyView)
async def journey_location(booking_id: UUID, data: JourneyFix, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    await limit(db, "journey_fix", str(actor.id), 30, 60)
    return await publish_fix(db, await read_journey(db, booking_id, actor.id, lock=True), data)


@router.post("/bookings/{booking_id}/journey/location-session", response_model=JourneyTrackingToken)
async def journey_location_session(booking_id: UUID, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    journey = await read_journey(db, booking_id, actor.id)
    return issue_tracking_token(journey, actor.id, identity.session)


@router.put("/bookings/{booking_id}/journey/location-session", response_model=JourneyTrackingState)
async def journey_background_location(
    booking_id: UUID, data: JourneyFix, db: Database,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
):
    actor_id = await tracking_evaluator(db, booking_id, credentials.credentials if credentials else "")
    await limit(db, "journey_fix", str(actor_id), 30, 60)
    journey = await read_journey(db, booking_id, actor_id, lock=True)
    if not journey.home or not journey.evaluator:
        raise HTTPException(404, detail={"code": "BOOKING_NOT_FOUND"})
    result = await publish_fix(db, journey, data)
    return JourneyTrackingState(active=result.can_share)


@router.delete("/bookings/{booking_id}/journey/location", status_code=204)
async def journey_stop(booking_id: UUID, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    stop_sharing(await read_journey(db, booking_id, actor.id, lock=True))
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.post("/bookings/{booking_id}/journey/arrival", response_model=JourneyView)
async def journey_arrival(booking_id: UUID, db: Database, identity: CurrentUser, data: JourneyFix | None = None):
    actor = await confirm_current_session(db, identity)
    journey = await read_journey(db, booking_id, actor.id, lock=True)
    if not journey.evaluator or journey.record.request.status != "confirmed":
        raise HTTPException(404, detail={"code": "BOOKING_NOT_FOUND"})
    timestamp = now()
    if not journey.scheduled_day_reached(timestamp):
        raise HTTPException(409, detail={"code": "JOURNEY_NOT_ACTIVE"})
    if journey.inspection:
        raise HTTPException(409, detail={"code": "INSPECTION_ALREADY_STARTED"})
    require_nearby(journey, data)
    row = journey.state
    if row is None:
        row = BookingJourney(booking_id=booking_id)
        db.add(row)
        journey.state = row
    row.departed_at = row.departed_at or timestamp
    await record_arrival(db, journey, row, timestamp)
    row.received_at = timestamp
    row.latitude = row.longitude = None
    row.travel_start_distance_m = None
    return journey.view(timestamp)


@router.post("/bookings/{booking_id}/journey/route", response_model=JourneyRouteView)
async def journey_route(booking_id: UUID, data: JourneyRouteInput, db: Database, identity: CurrentUser):
    journey = await read_journey(db, booking_id, identity.user.id)
    at = now()
    if journey.destination is None or not (journey.sharing_open(at) if journey.home else journey.center_route_open(at)):
        if not journey.home and not journey.customer:
            raise HTTPException(404, detail={"code": "BOOKING_NOT_FOUND"})
        raise HTTPException(409, detail={"code": "JOURNEY_NOT_ACTIVE"})
    if journey.home:
        origin = journey.fresh_position(at)
    else:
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


@router.get("/bookings/{booking_id}/messages", response_model=list[ChatMessageView])
async def booking_messages(booking_id: UUID, db: Database, identity: CurrentUser):
    return await latest_messages(db, conversation(await read_journey(db, booking_id, identity.user.id)))


@router.get("/bookings/{booking_id}/messages/{message_id}/photo")
async def booking_message_photo(booking_id: UUID, message_id: UUID, db: Database, identity: CurrentUser):
    await read_journey(db, booking_id, identity.user.id)
    return await message_photo(db, booking_id, message_id)


@router.post("/bookings/{booking_id}/messages/read", status_code=204)
async def read_booking_messages(booking_id: UUID, data: ChatMessageRead, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    await limit(db, "booking_message_read", str(actor.id), 60, 60)
    journey = await read_journey(db, booking_id, actor.id)
    customer = journey.record.quote.customer_id
    # The company may also write to the customer; the evaluator only answers for what the customer says.
    scope = (BookingMessage.booking_id == booking_id,
             BookingMessage.sender_id != customer if journey.customer else BookingMessage.sender_id == customer)
    marker = (await db.execute(select(BookingMessage.created_at, BookingMessage.id).where(
        *scope, BookingMessage.id == data.through_message_id,
    ))).one_or_none()
    if marker is not None:
        await db.execute(update(BookingMessage).where(
            *scope, BookingMessage.read_at.is_(None),
            tuple_(BookingMessage.created_at, BookingMessage.id) <= tuple_(marker.created_at, marker.id),
        ).values(read_at=now()))
    return Response(status_code=204)


@router.post("/bookings/{booking_id}/messages", response_model=ChatMessageView, status_code=201)
async def send_booking_message(booking_id: UUID, data: ChatMessageCreate, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    await limit(db, "booking_message", str(actor.id), 30, 60)
    journey = await read_journey(db, booking_id, actor.id, lock=True)
    if journey.record.request.status != "confirmed" or (journey.inspection and journey.inspection.status == "submitted"):
        raise HTTPException(409, detail={"code": "BOOKING_CHAT_CLOSED"})
    body = data.body.strip()
    if not body and not data.photo:
        raise HTTPException(422, detail={"code": "MESSAGE_REQUIRED"})
    row = await save_message(db, booking_id, actor.id, body, data.photo)
    recipient = journey.record.block.evaluator_id if journey.customer else journey.record.quote.customer_id
    await enqueue_push(db, {recipient}, "evaluator_message" if journey.customer else "customer_message", booking_id, event_id=row.id)
    if journey.customer:
        await alert_managers(db, journey.record.request.company_id, "message", "company_message", row.id)
    return (await message_views(db, conversation(journey), [row]))[0]


@router.get("/bookings/{booking_id}/cancellation-preview", response_model=CancellationPreview)
async def preview_booking_cancellation(booking_id: UUID, db: Database, identity: CurrentUser):
    journey = await read_journey(db, booking_id, identity.user.id)
    if not journey.customer:
        raise HTTPException(404, detail={"code": "BOOKING_NOT_FOUND"})
    checkout = await payments.request_checkout(db, journey.record.request.id)
    if checkout is None:
        return CancellationPreview(fee_minor=0, release_minor=0, currency=journey.record.quote.currency, stage="free")
    quote = await db.get_one(CheckoutQuote, checkout.id)
    return await cancellation.preview(db, quote, checkout, await db.get(Payment, checkout.id), legacy_live=True)


@router.post("/bookings/{booking_id}/cancel-live", response_model=JourneyView)
async def cancel_live_booking(booking_id: UUID, data: BookingCancellation, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    journey = await read_journey(db, booking_id, actor.id, lock=True, include_cancelled_evaluator=True)
    if journey.record.request.status == "cancelled":
        return journey.view(now())
    if journey.inspection and journey.inspection.status == "submitted":
        raise HTTPException(409, detail={"code": "BOOKING_ALREADY_COMPLETED"})
    kind = "customer" if journey.customer else "evaluator"
    if kind == "evaluator" and not (data.reason or "").strip():
        raise HTTPException(422, detail={"code": "CANCELLATION_REASON_REQUIRED"})
    await cancel_inspection(db, journey.record.request, journey.record.quote.starts_at, actor.id, kind,
                            data.reason, journey.record.block, force=True)
    if not (kind == "evaluator" and journey.inspection is None and await replace_live_assignment(
        db, journey.record.request, journey.record.booking, journey.state,
    )):
        await payments.cancel_request_payment(db, journey.record.request.id, kind, legacy_live=True,
                                              accepted_fee_minor=data.accepted_fee_minor)
        if journey.immediate and (checkout := await payments.request_checkout(db, journey.record.request.id)):
            # Before the trip starts the visible card still belongs to the search.
            await journey_push(db, journey.record.quote.customer_id, checkout.id, f"ended:{int(now().timestamp())}")
        if kind == "evaluator":
            await enqueue_push(db, {journey.record.quote.customer_id}, "booking_cancelled", booking_id)
            await journey_push(db, journey.record.quote.customer_id, booking_id, "cancelled")
    await db.execute(text("SELECT pg_notify('evaluator_realtime', 'refresh')"))
    return journey.view(now())
