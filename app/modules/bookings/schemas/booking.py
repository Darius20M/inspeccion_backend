from datetime import datetime
from typing import Literal
from uuid import UUID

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
    checkout_id: UUID | None = None
    vehicle_description: str | None = None
    vehicle_photo_url: str | None = None
