from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from app.roles.shared import Position


class StartSearch(Position):
    radius_km: int = Field(default=10, ge=1, le=50)


class SearchCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    search_id: UUID


class UpdatePosition(Position):
    search_id: UUID


class RequestSelection(BaseModel):
    service_name: str
    vehicle_class: str
    modality: Literal["home", "center"]
    timing: Literal["now", "scheduled"]
    starts_at: datetime
    timezone: str
    duration_minutes: int
    extras: list[str]


class SearchRequest(BaseModel):
    id: UUID
    source: Literal["checkout"]
    customer_name: str
    vehicle: str
    position: Position
    approximate: bool
    location_label: str
    distance_meters: int
    criteria_warnings: list[Literal[
        "outside_schedule", "schedule_not_configured", "price_outside_range",
        "outside_customer_radius", "outside_evaluator_radius",
    ]] = Field(default_factory=list)
    amount_minor: int
    currency: str
    notified_at: datetime
    expires_at: datetime
    selection: RequestSelection | None = None


class RequestAddress(BaseModel):
    address: str | None


class DrivingRoute(BaseModel):
    provider: Literal["mapbox", "google"]
    selection: Literal["shortest_available_driving_route"] = "shortest_available_driving_route"
    distance_meters: int = Field(ge=0)
    duration_seconds: int = Field(ge=0)
    coordinates: Annotated[list[tuple[float, float]], Field(min_length=2, max_length=20000)]


class Assignment(BaseModel):
    request: SearchRequest
    booking_id: UUID | None
    status: Literal["awaiting_customer", "assigned"] = "assigned"
    route: DrivingRoute | None
    accepted_at: datetime


class Snapshot(BaseModel):
    type: Literal["snapshot"] = "snapshot"
    server_time: datetime
    search_id: UUID | None = None
    active: bool = False
    accept_any_request: bool = False
    position: Position | None = None
    requests: list[SearchRequest] = Field(default_factory=list)
    assignment: Assignment | None = None
    # Backwards compatibility for Expo bundles cached before test requests were removed.
    test_requests_enabled: bool = False
