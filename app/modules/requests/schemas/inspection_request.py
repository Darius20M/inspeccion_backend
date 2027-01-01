from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints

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


class Review(BaseModel):
    stars: int
    comment: str | None
    comment_private: bool


class CompanyReview(Review):
    reply: str | None = None
    replied_at: datetime | None = None
    booking_id: UUID
    request_id: UUID
    created_at: datetime
    customer_name: str
    evaluator: EvaluatorView
    vehicle_description: str | None
    vehicle_photo_url: str | None


class ReviewSummary(BaseModel):
    count: int
    average: float | None
    by_stars: list[int] = Field(description="How many of 5, 4, 3, 2 and 1 stars")


class ReviewTotals(ReviewSummary):
    evaluator_id: UUID
    latest_comment: str | None


class CompanyReviews(ReviewSummary):
    evaluators: list[ReviewTotals]
    reviews: list[CompanyReview]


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
    review: Review | None = None
    # When the company cancels, the appointment goes to another one instead of ending.
    finds_replacement: bool = False
    income_minor: int | None = None


class InspectionProgress(BaseModel):
    recorded: int
    total: int
    current: str | None


class TeamActivity(BaseModel):
    id: UUID
    full_name: str
    phone: str | None = None
    request_id: UUID | None = None
    status: Literal["evaluating", "arrived", "on_the_way", "free"]
    vehicle_description: str | None = None
    position: Coordinates | None = None
    progress: InspectionProgress | None = None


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


class CompanyPayment(BaseModel):
    id: str
    kind: Literal["evaluation", "cancellation", "refund"]
    amount_minor: int
    paid_at: datetime
    # When the work that a refund takes back was charged, and whether it was a cancellation.
    charged_at: datetime | None = Field(default=None, exclude=True)
    was_cancelled: bool = Field(default=False, exclude=True)
    request_id: UUID | None
    customer_name: str
    evaluator: EvaluatorView | None
    service_name: str | None
    vehicle_description: str | None
    vehicle_photo_url: str | None
    vehicle_class: str | None = None
    modality: str | None = None
    base_minor: int = 0
    travel_minor: int = 0
    extras_minor: int = 0
    commission_minor: int = 0


class CompanyPayments(BaseModel):
    timezone: str
    currency: str
    week_start: date
    has_earlier: bool
    payments: list[CompanyPayment]


class CustomerRequestView(RequestView):
    updated_at: datetime | None = None
    checkout_id: UUID | None = None
    vehicle_description: str | None = None
    vehicle_photo_url: str | None = None
