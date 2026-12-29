from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.integrations.maps.client import Point
from app.modules.bookings.journey_status import journey_status
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.journey import BookingJourney
from app.modules.bookings.schemas.journey import JourneyFix, JourneyInspectionProgress, JourneyRouteView, JourneyStep, JourneyView
from app.modules.centers.models.center import Center
from app.modules.checkout.models.checkout import Checkout, CheckoutOffer, CheckoutQuote
from app.modules.eligibility.schemas.coverage import Coordinates
from app.modules.inspections.twin import progress
from app.modules.inspections.models.inspection import Inspection, InspectionTemplate
from app.modules.markets.models.market import Market
from app.modules.notifications.services.push import enqueue_push, journey_push
from app.modules.pricing.models.rate import Quote
from app.modules.pricing.services.quote import great_circle_meters
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.repositories.inspection_request import (
    RequestRecord,
    assigned_evaluator_access,
    request_records,
)

FIX_TTL = timedelta(seconds=45)
SHARING_LEAD = timedelta(minutes=90)
MIN_FIX_INTERVAL = timedelta(seconds=3)
ARRIVAL_METERS = 150
# Declaring the arrival by hand tolerates poor signal and imprecise pins, not a different neighbourhood.
MANUAL_ARRIVAL_METERS = 500
MIN_VERIFIED_PROGRESS_METERS = 200
CARD_ETA_SECONDS = 120


def coordinates(point: Point) -> Coordinates:
    return Coordinates(latitude=point[0], longitude=point[1])


@dataclass
class Journey:
    record: RequestRecord
    inspection: Inspection | None
    state: BookingJourney | None
    customer: bool
    evaluator: bool
    route: JourneyRouteView | None = None
    scheduled_timezone: str | None = None
    immediate: bool = False
    entrance_instructions: str | None = None
    inspection_progress: JourneyInspectionProgress | None = None

    @property
    def home(self) -> bool:
        return self.record.rate.modality == "home"

    @property
    def destination(self) -> Point | None:
        quote = self.record.quote
        if self.home:
            if quote.destination_latitude is not None and quote.destination_longitude is not None:
                return quote.destination_latitude, quote.destination_longitude
        elif quote.center_snapshot:
            return quote.center_snapshot["latitude"], quote.center_snapshot["longitude"]
        return None

    @property
    def may_publish(self) -> bool:
        return self.evaluator if self.home else self.customer

    def scheduled_day_reached(self, at: datetime) -> bool:
        if not self.scheduled_timezone:
            return True
        zone = ZoneInfo(self.scheduled_timezone)
        return at.astimezone(zone).date() >= self.record.quote.starts_at.astimezone(zone).date()

    def can_start_inspection(self, at: datetime) -> bool:
        return bool(
            self.evaluator and self.record.request.status == "confirmed" and self.record.block.status == "confirmed"
            and not self.inspection and (
                at >= self.record.quote.starts_at or (self.immediate and self.state and self.state.arrived_at is not None)
            )
        )

    def sharing_open(self, at: datetime) -> bool:
        quote = self.record.quote
        return (
            self.record.request.status == "confirmed" and self.record.block.status == "confirmed" and
            not self.inspection and not (self.home and self.state and self.state.arrived_at) and
            self.scheduled_day_reached(at) and
            quote.starts_at - SHARING_LEAD <= at <= quote.ends_at + SHARING_LEAD
        )

    def require_sharing_destination(self, at: datetime) -> Point:
        destination = self.destination
        if not self.sharing_open(at) or destination is None:
            raise HTTPException(409, detail={"code": "JOURNEY_NOT_ACTIVE"})
        return destination

    def center_route_open(self, at: datetime) -> bool:
        return (not self.home and self.customer and self.record.request.status == "confirmed" and
                not self.inspection and at <= self.record.quote.ends_at + SHARING_LEAD)

    def fresh_position(self, at: datetime) -> Point | None:
        row = self.state
        if (self.home and self.sharing_open(at) and row and row.received_at and row.received_at >= at - FIX_TTL and
                row.latitude is not None and row.longitude is not None):
            return row.latitude, row.longitude
        return None

    def view(self, at: datetime) -> JourneyView:
        position = self.fresh_position(at)
        status = journey_status(
            inspection_status=self.inspection.status if self.inspection else None,
            departed=bool(self.state and self.state.departed_at), arrived=bool(self.state and self.state.arrived_at),
            cancelled=self.record.request.status != "confirmed",
        )
        destination = self.destination if status not in {"completed", "cancelled"} else None
        request, booking = self.record.request, self.record.booking
        inspection = self.inspection
        received = request.created_at
        assigned = booking.confirmed_at
        departed = self.state.departed_at if self.state else None
        arrived = self.state.arrived_at if self.state else None
        started = inspection.started_at if inspection else None
        completed = inspection.submitted_at if inspection and inspection.status == "submitted" else None
        active_index = 5 if completed else 4 if started else 4 if arrived else 3 if departed else 2
        steps = [
            JourneyStep(key="received", title="Solicitud recibida", at=received, complete=True, active=active_index == 0),
            JourneyStep(key="assigned", title="Evaluador asignado", at=assigned, complete=assigned is not None, active=active_index == 1),
            JourneyStep(key="en_route", title="Evaluador en camino" if self.home else "Trayecto al centro",
                        at=departed, complete=arrived is not None, active=active_index == 2),
            JourneyStep(key="arrived", title="Llegada del evaluador" if self.home else "Llegada al centro",
                        at=arrived, complete=arrived is not None, active=active_index == 3),
            JourneyStep(key="in_progress", title="Informe en proceso", at=started, complete=completed is not None, active=active_index == 4),
            JourneyStep(key="completed", title="Cita completada", at=completed, complete=completed is not None, active=active_index == 5),
        ]
        return JourneyView(
            booking_id=self.record.booking.id, modality="home" if self.home else "center", status=status,
            evaluator_name=self.record.booking.evaluator_name,
            destination=coordinates(destination) if destination else None,
            position=coordinates(position) if position else None,
            position_at=(self.state.received_at.astimezone(UTC)
                         if status == "en_route" and self.home and self.sharing_open(at) and self.state
                         and self.state.received_at else None),
            starts_at=self.record.quote.starts_at.astimezone(UTC),
            total_minor=self.record.quote.total_minor if self.customer else None,
            currency=self.record.quote.currency if self.customer else None,
            can_share=self.may_publish and self.sharing_open(at) and destination is not None,
            can_route=self.center_route_open(at) and destination is not None,
            can_start_inspection=self.can_start_inspection(at),
            center=self.record.quote.center_snapshot if not self.home else None,
            entrance_instructions=self.entrance_instructions if self.customer and destination and not self.home else None,
            inspection_id=self.inspection.id if self.inspection else None,
            inspection_progress=self.inspection_progress if status == "in_progress" and self.customer else None,
            replacement_checkout_id=(self.state.replacement_checkout_id
                                     if status == "cancelled" and self.customer and self.state else None),
            timeline=steps,
            route=self.route,
        )


async def read_journey(
    db: AsyncSession, booking_id: UUID, actor_id: UUID, *, lock: bool = False, include_progress: bool = False,
    include_cancelled_evaluator: bool = False,
) -> Journey:
    customer = Quote.customer_id == actor_id
    evaluator = assigned_evaluator_access(actor_id, include_cancelled_live=include_cancelled_evaluator)
    query = request_records().add_columns(Inspection, BookingJourney, customer, evaluator, Center.entrance_instructions).outerjoin(
        Inspection, Inspection.booking_id == Booking.id,
    ).outerjoin(BookingJourney, BookingJourney.booking_id == Booking.id).outerjoin(Center, Center.id == Quote.center_id).where(
        Booking.id == booking_id, or_(customer, evaluator),
    )
    if lock:
        # The same reservation lock serializes assignment, cancellation and inspection writes.
        key = await db.scalar(query.with_only_columns(InspectionRequest.id).with_for_update(of=InspectionRequest))
        if key is None:
            raise HTTPException(404, detail={"code": "BOOKING_NOT_FOUND"})
    row = (await db.execute(query)).one_or_none()
    if row is None:
        raise HTTPException(404, detail={"code": "BOOKING_NOT_FOUND"})
    journey = Journey(RequestRecord(*row[:5]), *row[5:9], entrance_instructions=row[9])
    checkout = await db.scalar(select(Checkout).where(Checkout.request_id == journey.record.request.id))
    checkout_quote = await db.get(CheckoutQuote, checkout.id) if checkout else None
    journey.immediate = bool(checkout_quote and checkout_quote.timing == "now" and not journey.record.request.scheduled_publication)
    if journey.record.request.scheduled_publication or (checkout_quote and checkout_quote.timing == "scheduled"):
        market = await db.get(Market, journey.record.quote.market_id)
        journey.scheduled_timezone = market.timezone
    if checkout and checkout.status == "awaiting_customer":
        raise HTTPException(409, detail={"code": "CUSTOMER_ACCEPTANCE_REQUIRED"})
    inspection = journey.inspection
    if (include_progress and journey.customer and journey.record.request.status == "confirmed"
            and inspection and inspection.status == "draft"):
        fields = await db.scalar(select(InspectionTemplate.fields).where(InspectionTemplate.id == inspection.template_id))
        if fields:
            journey.inspection_progress = JourneyInspectionProgress(**progress(inspection, fields))
    if checkout:
        offer = await db.scalar(select(CheckoutOffer).where(
            CheckoutOffer.checkout_id == checkout.id, CheckoutOffer.status == "accepted",
        ))
        route = offer.details.get("route") if offer else None
        if route:
            journey.route = JourneyRouteView(
                distance_meters=route["distance_meters"], duration_seconds=route["duration_seconds"],
                points=[Coordinates(latitude=lat, longitude=lng) for lng, lat in route["coordinates"]],
            )
    return journey


def require_nearby(journey: Journey, fix: JourneyFix | None) -> None:
    destination = journey.destination
    if fix is None or destination is None or not journey.home:
        return
    if great_circle_meters((fix.latitude, fix.longitude), destination) > MANUAL_ARRIVAL_METERS + fix.accuracy_meters:
        raise HTTPException(409, detail={"code": "ARRIVAL_TOO_FAR"})


async def record_arrival(db: AsyncSession, journey: Journey, row: BookingJourney, at: datetime) -> None:
    if row.arrived_at is not None:
        return
    row.arrived_at = at
    if journey.home:
        await enqueue_push(db, {journey.record.quote.customer_id}, "arrival", journey.record.booking.id)
        await journey_push(db, journey.record.quote.customer_id, journey.record.booking.id, "arrived")
    await notify_progress(db)


async def notify_progress(db: AsyncSession) -> None:
    await db.execute(text("SELECT pg_notify('evaluator_realtime', 'refresh')"))


async def publish_fix(db: AsyncSession, journey: Journey, fix: JourneyFix) -> JourneyView:
    at = now()
    if not journey.may_publish:
        raise HTTPException(404, detail={"code": "BOOKING_NOT_FOUND"})
    destination = journey.require_sharing_destination(at)
    if fix.accuracy_meters > 100:
        raise HTTPException(422, detail={"code": "JOURNEY_FIX_INACCURATE"})
    point = (fix.latitude, fix.longitude)
    if great_circle_meters(point, destination) > 200_000:
        raise HTTPException(422, detail={"code": "JOURNEY_FIX_TOO_FAR"})
    row = journey.state
    if row and row.received_at and at - row.received_at < MIN_FIX_INTERVAL:
        return journey.view(at)
    if row is None:
        row = BookingJourney(booking_id=journey.record.booking.id)
        db.add(row)
        journey.state = row
    first_fix = row.departed_at is None
    window = int(at.timestamp()) // CARD_ETA_SECONDS
    new_window = row.received_at is None or int(row.received_at.timestamp()) // CARD_ETA_SECONDS != window
    row.departed_at = row.departed_at or at
    distance = great_circle_meters(point, destination)
    if journey.home and row.travel_verified_at is None:
        if row.travel_start_distance_m is None:
            row.travel_start_distance_m = max(0, int(distance - fix.accuracy_meters))
        elif row.travel_start_distance_m - distance >= MIN_VERIFIED_PROGRESS_METERS + fix.accuracy_meters:
            row.travel_verified_at = at
            row.travel_start_distance_m = None
    row.received_at = at
    if distance + fix.accuracy_meters <= ARRIVAL_METERS:
        if journey.home:
            row.arrival_verified_at = at
            row.travel_start_distance_m = None
        await record_arrival(db, journey, row, at)
    elif first_fix:
        await notify_progress(db)
    if journey.home:
        row.latitude, row.longitude = (None, None) if row.arrived_at else point
        if not row.arrived_at and (first_fix or new_window):
            await journey_push(db, journey.record.quote.customer_id, journey.record.booking.id,
                               "en_route" if first_fix else f"eta:{window}")
    return journey.view(at)


def stop_sharing(journey: Journey) -> None:
    if not journey.may_publish:
        raise HTTPException(404, detail={"code": "BOOKING_NOT_FOUND"})
    if journey.state:
        journey.state.latitude = journey.state.longitude = None
        if journey.home:
            journey.state.received_at = None
            journey.state.travel_start_distance_m = None


async def purge_stale_positions(db: AsyncSession) -> None:
    await db.execute(update(BookingJourney).where(
        BookingJourney.latitude.is_not(None), BookingJourney.received_at < now() - FIX_TTL,
    ).values(latitude=None, longitude=None))
