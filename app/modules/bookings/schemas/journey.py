from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.modules.auth.schemas.authentication import Input
from app.modules.eligibility.schemas.coverage import Coordinates


class JourneyFix(Coordinates):
    accuracy_meters: Annotated[float, Field(ge=0, le=5000, allow_inf_nan=False)]


class JourneyRouteInput(Input):
    origin: Coordinates | None = None


class JourneyView(BaseModel):
    booking_id: UUID
    modality: Literal["home", "center"]
    status: Literal["assigned", "en_route", "arrived", "in_progress", "completed", "cancelled"]
    evaluator_name: str
    destination: Coordinates | None
    position: Coordinates | None
    position_at: datetime | None
    starts_at: datetime
    can_share: bool
    inspection_id: UUID | None


class JourneyRouteView(BaseModel):
    distance_meters: int
    duration_seconds: int
    points: list[Coordinates]
