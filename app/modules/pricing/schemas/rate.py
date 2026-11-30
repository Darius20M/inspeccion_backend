from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from app.modules.auth.schemas.authentication import Input
from app.modules.eligibility.schemas.coverage import Coordinates
from app.modules.pricing.models.rate import MAX_BASE_MINOR

Modality = Literal["home", "center"]


class RateInput(Input):
    base_minor: Annotated[int, Field(ge=1, le=MAX_BASE_MINOR, strict=True)]
    duration_minutes: Annotated[int, Field(ge=5, le=480, strict=True)] | None = None
    active: bool = True


class RateView(BaseModel):
    id: UUID
    provider_id: UUID
    service_type_id: UUID
    vehicle_class_id: UUID
    modality: Modality
    version: int
    base_minor: int
    currency: str
    duration_minutes: int
    active: bool
    created_at: datetime


class ServiceSlot(Input):
    service_type_id: UUID
    vehicle_class_id: UUID
    starts_at: AwareDatetime
    modality: Modality
    destination: Coordinates | None = None

    @model_validator(mode="after")
    def validate_destination(self):
        if (self.modality == "home") != (self.destination is not None):
            raise ValueError("Destination coordinates are required only for home service")
        return self


class QuoteInput(ServiceSlot):
    provider_id: UUID
    center_id: UUID | None = None

    @model_validator(mode="after")
    def validate_center(self):
        if (self.modality == "center") != (self.center_id is not None):
            raise ValueError("A center is required only for center service")
        return self


class EstimateInput(ServiceSlot):
    market_id: UUID


class QuoteCenter(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    address: str
    latitude: float
    longitude: float


class QuoteView(BaseModel):
    id: UUID
    provider_id: UUID
    service_type_id: UUID
    vehicle_class_id: UUID
    modality: Modality
    market_id: UUID
    rate_id: UUID
    rate_version: int
    policy_version: int
    center_id: UUID | None
    center: QuoteCenter | None
    distance_meters: int
    currency: str
    base_minor: int
    travel_minor: int
    service_minor: int = 0
    extras_minor: int = 0
    tax_minor: int
    total_minor: int
    starts_at: datetime
    ends_at: datetime
    expires_at: datetime


class EstimateView(BaseModel):
    status: Literal["available", "insufficient_samples"]
    currency: str
    min_minor: int | None
    max_minor: int | None
    expires_at: datetime
