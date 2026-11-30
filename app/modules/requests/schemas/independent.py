from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from app.modules.eligibility.schemas.coverage import Coordinates
from app.modules.pricing.schemas.rate import EstimateInput, Modality
from app.modules.requests.schemas.inspection_request import CancellationView


class IndependentCreate(EstimateInput):
    pass


class IndependentView(BaseModel):
    id: UUID
    market_id: UUID
    service_type_id: UUID
    vehicle_class_id: UUID
    modality: Modality
    destination: Coordinates | None
    status: Literal["collecting", "expired", "confirmed", "cancelled"]
    starts_at: datetime
    closes_at: datetime
    created_at: datetime
    booking_id: UUID | None
    cancellation: CancellationView | None
