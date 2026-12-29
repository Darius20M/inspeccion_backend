from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from app.modules.inspections.schemas.rating import CustomerRatingStatus
from app.modules.requests.schemas.inspection_request import (
    EvaluatorView,
    FulfillmentView,
)


class BookingView(FulfillmentView):
    id: UUID
    request_id: UUID
    status: Literal["confirmed", "cancelled"]
    confirmed_at: datetime
    evaluator: EvaluatorView
    scheduled_publication: bool = False


class CustomerBookingView(BookingView):
    updated_at: datetime | None = None
    checkout_id: UUID | None = None
    vehicle_description: str | None = None
    vehicle_photo_url: str | None = None
    service_rating: CustomerRatingStatus | None = None


class AssignedCustomerContact(BaseModel):
    full_name: str
    email: str
    phone: str | None
    city: str | None


class EvaluatorBookingDetails(BaseModel):
    customer: AssignedCustomerContact
    meeting_address: str | None
    vehicle_description: str | None
    vehicle_class: str
    service_name: str
    timezone: str
    requested_at: datetime
    departed_at: datetime | None
    arrived_at: datetime | None


class BookingDetailView(CustomerBookingView):
    evaluator_details: EvaluatorBookingDetails | None = None


class AssignedBookingView(BookingView):
    evaluator_details: EvaluatorBookingDetails | None = None
    vehicle_photo_url: str | None = None
    inspection_status: Literal["draft", "submitted"] | None = None
