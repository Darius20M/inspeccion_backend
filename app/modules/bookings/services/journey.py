from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import or_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.integrations.maps.client import Point
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.journey import BookingJourney
from app.modules.bookings.schemas.journey import JourneyFix, JourneyView
from app.modules.eligibility.schemas.coverage import Coordinates
from app.modules.inspections.models.inspection import Inspection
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


def coordinates(point: Point) -> Coordinates:
    return Coordinates(latitude=point[0], longitude=point[1])


@dataclass
class Journey:
    record: RequestRecord
    inspection: Inspection | None
    state: BookingJourney | None
    customer: bool
    evaluator: bool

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

    def sharing_open(self, at: datetime) -> bool:
        quote = self.record.quote
        return (
            self.record.request.status == "confirmed" and not self.inspection and
            quote.starts_at - SHARING_LEAD <= at <= quote.ends_at + SHARING_LEAD
        )

    def fresh_position(self, at: datetime) -> Point | None:
        row = self.state
        if (self.home and self.sharing_open(at) and row and row.received_at and row.received_at >= at - FIX_TTL and
                row.latitude is not None and row.longitude is not None):
            return row.latitude, row.longitude
        return None

    def view(self, at: datetime) -> JourneyView:
        position = self.fresh_position(at)
        status = "assigned"
        if self.record.request.status != "confirmed":
            status = "cancelled"
        elif self.inspection:
            status = "completed" if self.inspection.status == "submitted" else "in_progress"
        elif self.state and self.state.arrived_at:
            status = "arrived"
        elif self.state and self.state.departed_at:
            status = "en_route"
        destination = self.destination if status not in {"completed", "cancelled"} else None
        return JourneyView(
            booking_id=self.record.booking.id, modality="home" if self.home else "center", status=status,
            evaluator_name=self.record.booking.evaluator_name,
            destination=coordinates(destination) if destination else None,
            position=coordinates(position) if position else None,
            position_at=self.state.received_at.astimezone(UTC) if position else None,
            starts_at=self.record.quote.starts_at.astimezone(UTC),
            can_share=self.may_publish and self.sharing_open(at) and destination is not None,
            inspection_id=self.inspection.id if self.inspection else None,
        )


async def read_journey(db: AsyncSession, booking_id: UUID, actor_id: UUID, *, lock: bool = False) -> Journey:
    customer = Quote.customer_id == actor_id
    evaluator = assigned_evaluator_access(actor_id)
    query = request_records().add_columns(Inspection, BookingJourney, customer, evaluator).outerjoin(
        Inspection, Inspection.booking_id == Booking.id,
    ).outerjoin(BookingJourney, BookingJourney.booking_id == Booking.id).where(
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
    return Journey(RequestRecord(*row[:5]), *row[5:])


async def publish_fix(db: AsyncSession, journey: Journey, fix: JourneyFix) -> JourneyView:
    at = now()
    if not journey.may_publish:
        raise HTTPException(404, detail={"code": "BOOKING_NOT_FOUND"})
    destination = journey.destination
    if not journey.sharing_open(at) or destination is None:
        raise HTTPException(409, detail={"code": "JOURNEY_NOT_ACTIVE"})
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
    row.departed_at = row.departed_at or at
    row.received_at = at
    if great_circle_meters(point, destination) + fix.accuracy_meters <= ARRIVAL_METERS:
        row.arrived_at = row.arrived_at or at
    if journey.home:
        row.latitude, row.longitude = point
    return journey.view(at)


def stop_sharing(journey: Journey) -> None:
    if not journey.may_publish:
        raise HTTPException(404, detail={"code": "BOOKING_NOT_FOUND"})
    if journey.state:
        journey.state.latitude = journey.state.longitude = None


async def purge_stale_positions(db: AsyncSession) -> None:
    await db.execute(update(BookingJourney).where(
        BookingJourney.latitude.is_not(None), BookingJourney.received_at < now() - FIX_TTL,
    ).values(latitude=None, longitude=None))
