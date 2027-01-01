from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, StrictBool

from app.modules.auth.schemas.authentication import Input

Severity = Literal["minor", "moderate", "critical"]
Audience = Literal["buyer", "bank", "insurer"]


class CareRequest(BaseModel):
    """The latest request to the workshops for this finding."""
    id: UUID
    status: Literal["open", "booked", "done"]
    quotes: int
    can_finish: bool


class CareItem(BaseModel):
    key: str
    label: str
    severity: Severity | None
    note: str | None
    recommendation: str | None
    due_at: datetime
    resolved_at: datetime | None
    request: CareRequest | None = None


class CarePlanView(BaseModel):
    reminders: bool
    items: list[CareItem]


class CarePlanInput(Input):
    reminders: StrictBool


class FindingResolutionInput(Input):
    resolved: StrictBool


class ReportShareInput(Input):
    audience: Audience
    include_photos: StrictBool
    show_vin: StrictBool
    expires_in_days: Literal[7, 30, 90]


class ReportShareView(BaseModel):
    id: UUID
    audience: Audience
    include_photos: bool
    show_vin: bool
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None
    view_count: int
    last_viewed_at: datetime | None


class CreatedReportShare(BaseModel):
    share: ReportShareView
    token: str
    code: str


class PublicFinding(BaseModel):
    label: str
    severity: Severity | None
    note: str | None
    recommendation: str | None


class PublicPhoto(BaseModel):
    url: str
    caption: str | None


class PublicReportView(BaseModel):
    code: str
    sha256: str
    sealed_at: datetime
    # None for the QR of a Wallet card, valid until its owner withdraws it.
    expires_at: datetime | None
    audience: Audience
    vehicle: str | None
    vehicle_class: str
    service_name: str
    vin: str | None
    odometer_km: int | None
    evaluator_name: str
    evaluator_rating: float | None
    evaluator_reviews: int
    passed: int
    failed: int
    not_applicable: int
    findings: list[PublicFinding]
    photo_count: int
    photos: list[PublicPhoto]
