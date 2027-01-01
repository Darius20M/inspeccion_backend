from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, model_validator

from app.modules.auth.schemas.authentication import Input
from app.modules.availability.schemas.availability import HoursWindow, WeeklyHours
from app.modules.catalog.schemas.service_type import Title

# 5 MB once decoded.
ImageSource = Annotated[str, StringConstraints(min_length=1, max_length=7_000_000)]
AlertKind = Literal["request", "late", "report", "review", "cancelled", "message", "payout", "support"]


class PublicPageInput(Input):
    display_name: Title
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] = ""


class ImageInput(Input):
    kind: Literal["logo", "cover", "photo"]
    data: ImageSource


class ImageView(BaseModel):
    id: UUID
    url: str


class PublicPageView(BaseModel):
    provider_id: UUID
    display_name: str
    description: str
    logo: ImageView | None
    cover: ImageView | None
    photos: list[ImageView]
    rating: float | None
    rating_count: int
    completed_inspections: int


class PayoutAccountInput(Input):
    bank: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=80)]
    holder: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=120)]
    account_type: Literal["savings", "checking"]
    last4: Annotated[str, StringConstraints(pattern=r"^[0-9]{4}$")]


class PayoutAccountSave(PayoutAccountInput):
    # Older apps only send the last four digits.
    number: Annotated[str, StringConstraints(pattern=r"^[0-9]{6,20}$")] | None = None

    @model_validator(mode="after")
    def same_account(self):
        if self.number and not self.number.endswith(self.last4):
            raise ValueError("The number must end in its last four digits")
        return self


class PayoutAccountView(PayoutAccountInput):
    id: UUID


class BalanceMovement(BaseModel):
    id: str
    kind: Literal["evaluation", "cancellation", "refund", "withdrawal", "tip"]
    amount_minor: int
    at: datetime
    vehicle_description: str | None = None
    evaluator_name: str | None = None
    last4: str | None = None
    in_review: bool = False


class CompanyBalance(BaseModel):
    currency: str
    timezone: str
    available_minor: int
    in_review_minor: int
    fee_bps: int
    minimum_minor: int
    withdrawals_enabled: bool
    account: PayoutAccountView | None
    movements: list[BalanceMovement]
    next_before: datetime | None


class WithdrawalInput(Input):
    id: UUID
    account_id: UUID
    amount_minor: Annotated[int, Field(strict=True, gt=0, le=10_000_000_000)]
    expected_fee_minor: Annotated[int, Field(strict=True, ge=0, le=10_000_000_000)]


class WithdrawalView(BaseModel):
    id: UUID
    currency: str
    gross_minor: int
    fee_minor: int
    net_minor: int
    last4: str
    created_at: datetime


class ReportLine(BaseModel):
    name: str
    evaluations: int
    amount_minor: int


class ReportPerson(ReportLine):
    id: UUID
    average_rating: float | None


class MonthIncome(BaseModel):
    month: str
    amount_minor: int


class CompanyReport(BaseModel):
    month: str
    timezone: str
    currency: str
    has_earlier: bool
    evaluations: int
    amount_minor: int
    average_rating: float | None
    withdrawals: int
    months: list[MonthIncome]
    people: list[ReportPerson]
    vehicles: list[ReportLine]
    places: list[ReportLine]


class DayOffInput(Input):
    starts_on: date
    ends_on: date
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)] = ""

    @model_validator(mode="after")
    def check_order(self):
        if self.ends_on < self.starts_on:
            raise ValueError("Day off must end after it starts")
        return self


class DayOff(BaseModel):
    id: UUID
    starts_on: date
    ends_on: date
    note: str | None
    # The evaluator took it: the company sees it but cannot remove it.
    own: bool


class CalendarEvaluator(BaseModel):
    id: UUID
    full_name: str
    hours: list[HoursWindow]
    days_off: list[DayOff]


class CalendarVisit(BaseModel):
    request_id: UUID
    evaluator_id: UUID | None
    starts_at: datetime
    ends_at: datetime
    vehicle_description: str | None
    vehicle_photo_url: str | None
    state: Literal["awaiting", "scheduled", "on_the_way", "arrived", "evaluating", "completed"]


class CompanyCalendar(BaseModel):
    timezone: str
    week_start: date
    evaluators: list[CalendarEvaluator]
    visits: list[CalendarVisit]


class TeamHoursInput(Input):
    hours: WeeklyHours


class Conversation(BaseModel):
    booking_id: UUID
    request_id: UUID
    customer_name: str
    customer_phone: str | None
    evaluator_name: str | None
    vehicle_description: str | None
    state: Literal["scheduled", "on_the_way", "arrived", "evaluating", "completed", "cancelled"]
    open: bool
    last_body: str | None
    last_photo: bool
    last_at: datetime
    unread: int


class CompanyMessageInput(Input):
    body: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] = ""
    photo: ImageSource | None = None

    @model_validator(mode="after")
    def require_content(self):
        if not self.body and not self.photo:
            raise ValueError("Write a message or attach a photo")
        return self


class ReviewReplyInput(Input):
    reply: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=500)]


class CompanyAlert(BaseModel):
    id: str
    kind: AlertKind
    at: datetime
    unread: bool
    request_id: UUID | None = None
    booking_id: UUID | None = None
    customer_name: str | None = None
    evaluator_name: str | None = None
    vehicle_description: str | None = None
    starts_at: datetime | None = None
    text: str | None = None
    stars: int | None = None
    replied: bool = False
    rescheduled: bool = False
    amount_minor: int | None = None
    currency: str | None = None
    last4: str | None = None


class AlertSettings(Input):
    muted: Annotated[list[AlertKind], Field(max_length=8)] = []
    daily_email: bool = False


class CompanyAlerts(BaseModel):
    timezone: str
    unread: int
    alerts: list[CompanyAlert]
    settings: AlertSettings


class CompanySupportInput(Input):
    id: UUID
    category: Literal["report", "payment", "service", "other"]
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=500, pattern=r"^[^\x00]+$")]
    photos: Annotated[list[ImageSource], Field(max_length=4)] = []
