from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.modules.inspections.twin import System
from app.modules.auth.schemas.authentication import Input
from app.modules.bookings.journey_status import JourneyStatus
from app.modules.eligibility.schemas.coverage import Coordinates
from app.modules.pricing.schemas.rate import QuoteCenter


class JourneyFix(Coordinates):
    accuracy_meters: Annotated[float, Field(ge=0, le=5000, allow_inf_nan=False)]


class JourneyRouteInput(Input):
    origin: Coordinates | None = None


class JourneyTrackingToken(BaseModel):
    token: str
    expires_at: datetime


class JourneyTrackingState(BaseModel):
    active: bool


class JourneyStep(BaseModel):
    key: Literal["received", "assigned", "en_route", "arrived", "in_progress", "completed"]
    title: str
    at: datetime | None
    complete: bool
    active: bool


class JourneyRouteView(BaseModel):
    distance_meters: int
    duration_seconds: int
    points: list[Coordinates]


class ZoneProgress(BaseModel):
    key: System
    recorded: int
    total: int
    zones: list[System]


class JourneyInspectionProgress(BaseModel):
    revision: int
    updated_at: datetime
    mapping_version: int
    model_key: str | None
    systems: list[ZoneProgress]
    active_system: System | None
    recorded: int
    total: int


class JourneyView(BaseModel):
    booking_id: UUID
    modality: Literal["home", "center"]
    status: JourneyStatus
    evaluator_name: str
    evaluator_rating: float | None = None
    evaluator_photo_url: str | None = None
    meeting_address: str | None = None
    scheduled: bool = False
    timezone: str | None = None
    destination: Coordinates | None
    position: Coordinates | None
    position_at: datetime | None
    starts_at: datetime
    total_minor: int | None = None
    currency: str | None = None
    can_share: bool
    can_route: bool = False
    can_start_inspection: bool = False
    center: QuoteCenter | None = None
    entrance_instructions: str | None = None
    inspection_id: UUID | None
    inspection_progress: JourneyInspectionProgress | None = None
    replacement_checkout_id: UUID | None = None
    timeline: list[JourneyStep]
    route: JourneyRouteView | None = None


class ChatMessageCreate(Input):
    body: Annotated[str, Field(max_length=2000)] = ""
    photo: Annotated[str, Field(min_length=1, max_length=7_000_000)] | None = None


class ChatMessageRead(Input):
    through_message_id: UUID


class ChatMessageView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    sender_id: UUID
    body: str
    created_at: datetime
    read_at: datetime | None
    # Who speaks when it is neither the customer nor the evaluator.
    company_name: str | None = None
    from_customer: bool = False
    has_photo: bool = False


class BookingCancellation(Input):
    reason: Annotated[str, Field(max_length=250)] | None = None
    accepted_fee_minor: Annotated[int, Field(ge=0, strict=True)] | None = None
