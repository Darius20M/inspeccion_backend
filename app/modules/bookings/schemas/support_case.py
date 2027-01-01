from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, StringConstraints

from app.modules.auth.schemas.authentication import Input

SupportCategory = Literal["report", "payment", "service", "other"]
SupportText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=1500, pattern=r"^[^\x00]+$")]


class SupportCaseInput(Input):
    id: UUID
    category: SupportCategory
    description: SupportText


class SupportResponse(Input):
    response: SupportText


class SupportCaseView(BaseModel):
    id: UUID
    booking_id: UUID
    category: SupportCategory
    description: str
    created_at: datetime
    resolved_at: datetime | None
    response: str | None


class AdminSupportCaseView(SupportCaseView):
    booked_for: datetime
    service_name: str
    booking_status: str
    evaluator_name: str
    from_company: bool = False
    customer_name: str
    author_name: str
    vehicle: str | None
    vehicle_class: str
    vehicle_photo_url: str | None


class AdminSupportCasePage(BaseModel):
    items: list[AdminSupportCaseView]
    total: int
