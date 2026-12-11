from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel

from app.modules.auth.schemas.authentication import Input
from app.modules.catalog.schemas.service_type import Title
from app.modules.eligibility.schemas.coverage import Coordinates


class ScheduledSlot(Input):
    starts_at: AwareDatetime
    location: Coordinates


class ScheduledCreate(ScheduledSlot):
    id: UUID
    market_id: UUID
    service_type_id: UUID
    vehicle_class_id: UUID
    vehicle_description: Title


class ScheduledDecision(Input):
    proposal_id: UUID


class ScheduledView(BaseModel):
    id: UUID
    updated_at: datetime | None = None
    vehicle_description: str
    market: str
    service: str
    timezone: str
    starts_at: datetime
    editable_until: datetime
    status: Literal["published", "awaiting_customer", "accepted", "cancelled", "expired", "completed"]
    booking_id: UUID | None = None
    evaluator_name: str | None = None
    location: Coordinates | None = None
    customer_name: str | None = None
    proposal_id: UUID | None = None
    total_minor: int | None = None
    currency: str | None = None
    estimated_price: bool = False
