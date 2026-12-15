from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    Field,
    StrictInt,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.modules.auth.schemas.authentication import Input
from app.modules.bookings.journey_status import JourneyStatus
from app.modules.inspections.models.inspection import MAX_EVIDENCE
from app.modules.vehicles.schemas.intelligence import (
    VehicleCheckResult, VehicleDetails, VehicleFinding, VehicleIntelligence, VehicleVin,
)

FieldKey = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,39}$")]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Observation = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Notes = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Revision = Annotated[int, Field(strict=True, ge=1)]
OdometerKm = Annotated[int, Field(strict=True, ge=0, le=100_000_000)]


class ChecklistField(Input):
    key: FieldKey
    label: Label
    kind: Literal["check", "text", "integer"]
    required: bool = True


class TemplateInput(Input):
    title: Label
    fields: Annotated[list[ChecklistField], Field(min_length=1, max_length=48)]
    required_photos: Annotated[int, Field(strict=True, ge=0, le=MAX_EVIDENCE)] = 0

    @field_validator("fields")
    @classmethod
    def unique_keys(cls, fields: list[ChecklistField]) -> list[ChecklistField]:
        if len({field.key for field in fields}) != len(fields):
            raise ValueError("Checklist keys must be unique")
        return fields


class TemplateView(TemplateInput):
    id: UUID
    service_type_id: UUID
    version: int


class Answer(Input):
    value: Observation | StrictInt
    note: Observation | None = None


class DraftUpdate(Input):
    revision: Revision
    answers: Annotated[dict[FieldKey, Answer | None], Field(max_length=48)] = Field(default_factory=dict)
    notes: Notes | None = None
    vin: VehicleVin | None = None
    odometer_km: OdometerKm | None = None
    smart_checks: Annotated[dict[FieldKey, VehicleCheckResult], Field(max_length=16)] = Field(default_factory=dict)

    @model_validator(mode="after")
    def require_changes(self):
        if not self.answers and not self.smart_checks and not {"notes", "vin", "odometer_km"}.intersection(self.model_fields_set):
            raise ValueError("Draft update must include a change")
        return self


class SubmitInspection(Input):
    revision: Revision


class InspectionView(BaseModel):
    id: UUID
    booking_id: UUID
    status: Literal["draft", "submitted"]
    revision: int
    template: TemplateView
    answers: dict[str, Answer]
    notes: str | None
    vin: str | None
    odometer_km: int | None
    vehicle_intelligence: VehicleIntelligence | None = None
    customer_vehicle_details: VehicleDetails | None = None
    related_vehicle_findings: list[VehicleFinding] = Field(default_factory=list)
    smart_checks: dict[str, VehicleCheckResult] = Field(default_factory=dict)
    started_at: datetime
    submitted_at: datetime | None
    verified_photos: int
    report_status: Literal["pending", "ready", "failed"] | None


class ActiveInspectionView(BaseModel):
    request_id: UUID
    vehicle_class: str
    started_at: datetime


class ActiveReservationView(BaseModel):
    request_id: UUID
    booking_id: UUID
    vehicle_class: str
    display_at: datetime
    status: Literal["in_progress", "scheduled"]
    vehicle_description: str | None = None
    vehicle_photo_url: str | None = None
    journey_status: JourneyStatus | None = None
    journey_status_at: datetime | None = None
    modality: Literal["home", "center"] | None = None


class ReportView(BaseModel):
    id: UUID
    version: int
    status: Literal["pending", "ready", "failed"]
    ready_at: datetime | None
    size_bytes: int | None
    sha256: str | None
    download_url: str | None
