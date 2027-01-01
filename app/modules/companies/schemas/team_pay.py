from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from app.modules.auth.schemas.authentication import Input
from app.modules.memberships.permissions import Permission

PayMethod = Literal["transfer", "cash", "check"]
Money = Annotated[int, Field(strict=True, gt=0, le=100_000_000)]


class PayTerms(Input):
    kind: Literal["percent", "visit", "salary"]
    percent: Annotated[int, Field(strict=True, ge=1, le=100)] | None = None
    amount_minor: Money | None = None
    cancellations: bool = True

    @model_validator(mode="after")
    def one_amount(self):
        if (self.kind == "percent") != (self.percent is not None) or (self.kind == "percent") == (self.amount_minor is not None):
            raise ValueError("A percentage has no amount, and the other ways need one")
        return self


class PayLine(BaseModel):
    id: str
    kind: Literal["evaluation", "cancellation", "refund"]
    at: datetime
    vehicle_description: str | None
    vehicle_photo_url: str | None
    charged_minor: int
    share_minor: int


class PayRecord(BaseModel):
    id: UUID
    amount_minor: int
    method: PayMethod
    paid_at: datetime


class TeamPayPerson(BaseModel):
    id: UUID
    name: str
    terms: PayTerms | None
    evaluations: int
    charged_minor: int
    share_minor: int
    tips_minor: int
    paid_minor: int
    lines: list[PayLine]
    payments: list[PayRecord]


class TeamPay(BaseModel):
    month: str
    timezone: str
    currency: str
    has_earlier: bool
    income_minor: int
    people: list[TeamPayPerson]


class PayInput(Input):
    id: UUID
    month: date
    method: PayMethod
    # What the person saw. If a new appointment or tip came in meanwhile, nothing is written down.
    expected_minor: Money


class PermissionsInput(Input):
    permissions: Annotated[list[Permission], Field(max_length=9)]


class SetupInput(Input):
    home_only: bool


class CompanySetup(BaseModel):
    prices: int = Field(description="How many prices are published")
    lowest_minor: int | None
    currency: str
    zone_km: int | None
    center_address: str | None
    home_only: bool
    bank: bool
