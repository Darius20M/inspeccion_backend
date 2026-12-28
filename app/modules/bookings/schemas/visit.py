from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from app.modules.auth.schemas.authentication import Input
from app.modules.bookings.journey_status import JourneyStatus
from app.modules.inspections.twin import System

ShareAudience = Literal["seller", "family"]


class JourneyShareInput(Input):
    audience: ShareAudience


class JourneyShareView(BaseModel):
    id: UUID
    audience: ShareAudience
    token: str
    created_at: datetime
    view_count: int
    last_viewed_at: datetime | None


class PublicEvaluator(BaseModel):
    name: str
    rating: float | None
    photo_url: str | None


class PublicVehicle(BaseModel):
    name: str
    model: str | None
    photo_url: str | None


class PublicJourneyView(BaseModel):
    """What anyone with the link sees. It never carries the address, the position, prices or results."""
    status: JourneyStatus
    audience: ShareAudience
    starts_at: datetime
    timezone: str
    minutes: int | None
    updated_at: datetime | None
    recorded: int | None
    total: int | None
    evaluator: PublicEvaluator
    vehicle: PublicVehicle
    reviewed: list[System]


class PreparationInput(Input):
    keys: bool
    registration: bool
    space: bool
    receiver: bool
    ready: bool = False


class PreparationView(BaseModel):
    booking_id: UUID
    starts_at: datetime
    timezone: str
    editable: bool
    keys: bool
    registration: bool
    space: bool
    receiver: bool
    ready_at: datetime | None
    evaluator: PublicEvaluator
    vehicle: PublicVehicle
