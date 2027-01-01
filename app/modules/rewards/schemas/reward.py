from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints

from app.modules.auth.schemas.authentication import Input


class CodeInput(Input):
    code: Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^[A-Za-z0-9]{4,12}$")]


class QuoteCouponInput(Input):
    coupon_id: UUID | None


class CouponView(BaseModel):
    id: UUID
    kind: Literal["welcome", "friend"]
    friend_name: str | None
    amount_minor: int
    currency: str
    minimum_minor: int
    expires_at: datetime
    status: Literal["available", "used", "expired"]
    used_at: datetime | None = None
    vehicle_description: str | None = None


class InvitedFriend(BaseModel):
    name: str
    joined_at: datetime
    completed_at: datetime | None
    earned: bool


class Invitation(BaseModel):
    code: str
    amount_minor: int
    currency: str
    earned_this_year: int
    yearly_limit: int
    friends: list[InvitedFriend]


class TipInput(Input):
    amount_minor: Annotated[int, Field(strict=True, ge=5_000, le=1_000_000)]


class TipView(BaseModel):
    available: bool
    evaluator_name: str
    currency: str
    method_brand: str | None
    method_last4: str | None
    amount_minor: int | None = None
    created_at: datetime | None = None


class AskingPriceInput(Input):
    asking_minor: Annotated[int, Field(strict=True, ge=1_000_000, le=10_000_000_000)]


class MarketPrice(BaseModel):
    low_minor: int
    usual_minor: int
    high_minor: int
    listings: int


class RepairPrice(BaseModel):
    key: str
    label: str
    note: str | None
    amount_minor: int | None
    workshop: str | None


class VehicleMarket(BaseModel):
    vehicle_description: str | None
    vehicle_photo_url: str | None
    currency: str
    asking_minor: int | None
    market: MarketPrice | None
    repairs: list[RepairPrice]
