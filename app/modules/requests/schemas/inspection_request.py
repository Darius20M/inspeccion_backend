from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, StringConstraints

from app.modules.auth.schemas.authentication import Input
from app.modules.eligibility.schemas.coverage import Coordinates
from app.modules.pricing.schemas.rate import QuoteView

RequestStatus = Literal["awaiting_assignment", "confirmed", "cancelled", "expired"]
ActorKind = Literal["customer", "company", "evaluator", "system"]


class CreateRequest(Input):
    quote_id: UUID


class AssignEvaluator(Input):
    evaluator_id: UUID


class CancelRequest(Input):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=250)] | None = None


class EvaluatorView(BaseModel):
    id: UUID
    full_name: str


class CancellationView(BaseModel):
    at: datetime
    by: ActorKind
    reason: str | None


class FulfillmentView(BaseModel):
    company_id: UUID | None
    provider_name: str
    quote: QuoteView
    destination: Coordinates | None
    cancellation: CancellationView | None


class RequestView(FulfillmentView):
    id: UUID
    status: RequestStatus
    created_at: datetime
    assignment_deadline: datetime
    booking_id: UUID | None
    evaluator: EvaluatorView | None


class CompanyRequestView(RequestView):
    customer_name: str | None = None
    vehicle_description: str | None = None
    vehicle_photo_url: str | None = None
    service_name: str | None = None
    timezone: str | None = None
    meeting_address: str | None = None
    can_reassign: bool = False
    inspection_status: Literal["draft", "submitted"] | None = None
    departed_at: datetime | None = None
    arrived_at: datetime | None = None
    inspection_started_at: datetime | None = None


class TeamActivity(BaseModel):
    id: UUID
    full_name: str
    phone: str | None = None
    request_id: UUID | None = None
    status: Literal["evaluating", "arrived", "on_the_way", "free"]
    vehicle_description: str | None = None
    position: Coordinates | None = None


class CompanySummary(BaseModel):
    timezone: str
    currency: str
    requests_today: int
    appointments_today: int
    awaiting_assignment: int
    in_progress: int
    completed_this_week: int
    income_this_week_minor: int
    income_by_day_minor: list[int]
    team: list[TeamActivity]


class CustomerRequestView(RequestView):
    updated_at: datetime | None = None
    checkout_id: UUID | None = None
    vehicle_description: str | None = None
    vehicle_photo_url: str | None = None
