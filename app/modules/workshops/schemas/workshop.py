from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import available_timezones

from pydantic import AwareDatetime, BaseModel, Field, StrictBool, StringConstraints, field_validator, model_validator

from app.modules.auth.schemas.authentication import Input, Reason
from app.modules.availability.schemas.availability import HoursWindow, WeeklyHours
from app.modules.companies.schemas.workspace import ImageInput, ImageSource
from app.modules.eligibility.schemas.coverage import Coordinates
from app.modules.inspections.schemas.care import Severity
from app.modules.inspections.schemas.inspection import FieldKey

Timing = Literal["asap", "month", "compare"]
RequestStatus = Literal["open", "booked", "done", "cancelled"]
QuoteStatus = Literal["sent", "seen", "quoted", "declined"]
MAX_QUOTE_MINOR = 1_000_000_000


def words(size: int):
    return Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=size)]


def optional_words(size: int):
    return Annotated[str, StringConstraints(strip_whitespace=True, max_length=size)]


def unique(values: list) -> list:
    if len(values) != len(set(values)):
        raise ValueError("Repeated values")
    return values


class ImageLink(BaseModel):
    id: UUID
    url: str


class WorkshopReview(BaseModel):
    author: str
    vehicle: str | None
    repairs: str
    stars: int
    comment: str | None
    date: date


class WorkshopCard(BaseModel):
    id: UUID
    name: str
    sector: str
    address: str
    city: str
    timezone: str
    logo: str | None
    latitude: float
    longitude: float
    distance_meters: int
    rating: float | None
    rating_count: int
    warranty_months: int
    repairs: list[str]
    open_now: bool
    today: HoursWindow | None
    opens: HoursWindow | None
    response_hours: int | None


class RepairMatch(BaseModel):
    key: str
    label: str
    note: str | None
    jobs: int


class WorkshopProfile(WorkshopCard):
    kind: str
    phone: str
    # Without it the customer can only call.
    accepts_quotes: bool
    hours: list[HoursWindow]
    services: list[str]
    cover: str | None
    photos: list[ImageLink]
    matches: list[RepairMatch]
    stars: dict[int, int]
    reviews: list[WorkshopReview]


class Finding(BaseModel):
    key: str
    label: str
    severity: Severity | None = None
    note: str | None = None
    photos: list[UUID] = []


class PendingFinding(Finding):
    # The open request that already asks for it, if any.
    request_id: UUID | None = None


class WorkshopDirectory(BaseModel):
    vehicle: str | None
    latitude: float
    longitude: float
    radius_meters: int
    findings: list[PendingFinding]
    watching: bool
    accepts_quotes: bool
    workshops: list[WorkshopCard]


class RequestInput(Input):
    findings: Annotated[list[FieldKey], Field(min_length=1, max_length=20)]
    workshop_ids: Annotated[list[UUID], Field(min_length=1, max_length=5)]
    timing: Timing
    note: optional_words(300) = ""

    _unique = field_validator("findings", "workshop_ids")(unique)


class QuoteLine(Input):
    label: words(80)
    detail: optional_words(80) = ""
    amount_minor: Annotated[int, Field(ge=0, le=MAX_QUOTE_MINOR, strict=True)]


class QuoteView(BaseModel):
    id: UUID
    workshop: WorkshopCard
    status: QuoteStatus
    seen_at: datetime | None
    answered_at: datetime | None
    currency: str
    lines: list[QuoteLine] | None
    total_minor: int | None
    original_parts: bool | None
    work_days: int | None
    pickup: bool | None
    warranty_months: int | None
    message: str | None
    valid_until: date | None
    expired: bool
    messages: int


class VisitView(BaseModel):
    quote_id: UUID
    address: str
    city: str
    sector: str
    phone: str
    timezone: str
    starts_at: datetime
    booked_at: datetime
    repairing_at: datetime | None
    ready_at: datetime | None
    finished_at: datetime | None
    warranty_until: date | None
    can_change: bool
    can_finish: bool
    stars: int | None
    comment: str | None


class RequestView(BaseModel):
    id: UUID
    booking_id: UUID
    inspection_id: UUID
    vehicle: str | None
    status: RequestStatus
    timing: Timing
    note: str | None
    created_at: datetime
    findings: list[Finding]
    quotes: list[QuoteView]
    visit: VisitView | None


class VisitDay(BaseModel):
    day: date
    times: list[datetime]


class VisitInput(Input):
    quote_id: UUID
    starts_at: AwareDatetime


class FinishInput(Input):
    stars: Annotated[int, Field(ge=1, le=5, strict=True)]
    comment: optional_words(500) = ""


class MessageInput(Input):
    body: optional_words(1000) = ""
    photo: ImageSource | None = None

    @model_validator(mode="after")
    def require_content(self):
        if not self.body and not self.photo:
            raise ValueError("Write a message or add a picture")
        return self


class MessagesRead(Input):
    """The last message on screen, so one that arrives meanwhile stays unread."""
    message_id: UUID


class MessageView(BaseModel):
    id: UUID
    from_customer: bool
    body: str
    created_at: datetime
    read: bool
    has_photo: bool


# ---- platform side ----

class WorkshopInput(Coordinates):
    name: words(80)
    kind: words(60) = "Taller mecánico"
    tax_id: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[0-9-]{9,20}$")]
    phone: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^\+[1-9][0-9]{7,14}$")]
    sector: words(80)
    address: words(160)
    city: words(80)
    timezone: str = "America/Santo_Domingo"
    currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")] = "DOP"
    hours: Annotated[WeeklyHours, Field(min_length=1)]
    closed_on: Annotated[list[date], Field(max_length=60)] = []
    repairs: Annotated[list[FieldKey], Field(min_length=1, max_length=40)]
    services: Annotated[list[words(40)], Field(max_length=12)] = []
    warranty_months: Annotated[int, Field(ge=0, le=60, strict=True)]
    active: StrictBool = True

    _unique = field_validator("repairs", "services", "closed_on")(unique)

    @field_validator("timezone")
    @classmethod
    def known_timezone(cls, value: str) -> str:
        if value not in available_timezones():
            raise ValueError("Unknown timezone")
        return value


class WorkshopImageView(ImageLink):
    kind: str


class WorkshopAdminView(WorkshopInput):
    id: UUID
    images: list[WorkshopImageView]


class WorkshopStatusInput(Input):
    active: StrictBool
    reason: Reason | None = None

    @model_validator(mode="after")
    def explain_hiding(self):
        if not self.active and self.reason is None:
            raise ValueError("Hiding a workshop needs a reason")
        return self


class WorkshopImageInput(ImageInput):
    pass


class AnswerInput(Input):
    decline: StrictBool = False
    lines: Annotated[list[QuoteLine], Field(max_length=12)] = []
    original_parts: StrictBool = True
    work_days: Annotated[int, Field(ge=0, le=60, strict=True)] = 0
    pickup: StrictBool = False
    warranty_months: Annotated[int, Field(ge=0, le=60, strict=True)] = 0
    message: optional_words(500) = ""
    valid_days: Annotated[int, Field(ge=1, le=30, strict=True)] = 7

    @model_validator(mode="after")
    def has_price(self):
        if not self.decline and not 0 < sum(line.amount_minor for line in self.lines) <= MAX_QUOTE_MINOR:
            raise ValueError("A quote needs its price")
        return self


class AnswerView(BaseModel):
    """What the workshop already answered, so the platform can correct it."""
    lines: list[QuoteLine]
    original_parts: bool
    work_days: int
    pickup: bool
    warranty_months: int
    message: str | None
    valid_until: date


class ProgressInput(Input):
    step: Literal["repairing", "ready"]


class AdminQuoteView(BaseModel):
    id: UUID
    request_id: UUID
    workshop_id: UUID
    workshop_name: str
    status: QuoteStatus
    request_status: RequestStatus
    vehicle: str | None
    timing: Timing
    note: str | None
    findings: list[Finding]
    photo_urls: list[str]
    created_at: datetime
    currency: str
    total_minor: int | None
    answer: AnswerView | None
    chosen: bool
    visit_at: datetime | None
    repairing_at: datetime | None
    ready_at: datetime | None
    # Shared only after the customer books with this workshop.
    customer_name: str | None
    customer_phone: str | None
    messages: list[MessageView]
