import re
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, StringConstraints, model_validator

from app.modules.auth.schemas.authentication import Input
from app.modules.bookings.schemas.support_case import SupportCategory, SupportText
from app.modules.checkout.schemas.checkout import ScheduleRetry
from app.modules.companies.schemas.workspace import ImageSource
from app.modules.eligibility.schemas.coverage import Coordinates
from app.modules.pricing.schemas.rate import Modality

AlertGroup = Literal["trip", "changes", "messages", "report", "care", "quotes"]


class AlertChoices(Input):
    muted: Annotated[list[AlertGroup], Field(max_length=6)] = []
    email_reports: bool = False


class CustomerConversation(BaseModel):
    """`id` is the appointment for an evaluator or a company, and the quote for a workshop."""
    id: UUID
    kind: Literal["evaluator", "company", "workshop"]
    name: str
    company: str | None = None
    vehicle_photo_url: str | None = None
    logo: str | None = None
    workshop_id: UUID | None = None
    request_id: UUID | None = None
    subject: str | None
    starts_at: datetime | None = None
    open: bool
    last_body: str | None
    last_mine: bool
    last_at: datetime
    unread: int


class HelpCaseInput(Input):
    id: UUID
    category: SupportCategory
    description: SupportText
    booking_id: UUID | None = None
    photos: Annotated[list[ImageSource], Field(max_length=3)] = []


class HelpCaseView(BaseModel):
    id: UUID
    booking_id: UUID | None
    category: SupportCategory
    description: str
    created_at: datetime
    resolved_at: datetime | None
    response: str | None
    photos: int = 0


class AdminHelpCaseView(HelpCaseView):
    customer_id: UUID
    customer_name: str


class AdminHelpCasePage(BaseModel):
    items: list[AdminHelpCaseView]
    total: int


class FavoriteView(BaseModel):
    id: UUID
    kind: Literal["evaluator", "company", "workshop"]
    name: str
    photo: str | None = None
    logo: str | None = None
    rating: float | None
    rating_count: int
    modalities: list[Modality] = []
    services: list[str] = []
    warranty_months: int | None = None
    base_minor: int | None = None
    currency: str | None = None
    times: int = 0
    last_at: datetime | None = None
    # A workshop quotes a report, so this is the newest one the customer has.
    report_booking_id: UUID | None = None


class PastVisit(BaseModel):
    booking_id: UUID
    vehicle: str | None
    starts_at: datetime
    report: bool


class RepeatVisit(BaseModel):
    """What the last appointment with this provider had, ready to book it again."""
    details: ScheduleRetry
    modality: Modality
    location: Coordinates
    address: str | None
    center_id: UUID | None


class ProviderHistory(BaseModel):
    favorite: bool
    visits: list[PastVisit]
    repeat: RepeatVisit | None


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=120, pattern=r"^[^\x00]+$")]


def valid_tax_id(value: str) -> bool:
    """An RNC has nine digits and a cédula eleven; the last one checks the others."""
    digits = [int(character) for character in value]
    if len(digits) == 9:
        rest = sum(digit * weight for digit, weight in zip(digits, (7, 9, 8, 6, 5, 4, 3, 2))) % 11
        return digits[8] == {0: 2, 1: 1}.get(rest, 11 - rest)
    if len(digits) == 11:
        total = sum(sum(divmod(digit * (1 + index % 2), 10)) for index, digit in enumerate(digits[:10]))
        return digits[10] == (10 - total % 10) % 10
    return False


class TaxDetails(Input):
    kind: Literal["business", "person"]
    tax_id: str | None = None
    legal_name: Name
    email: EmailStr

    @model_validator(mode="after")
    def check_tax_id(self):
        if self.kind == "person":
            self.tax_id = None
            return self
        digits = re.sub(r"[\s-]", "", self.tax_id or "")
        if not digits.isascii() or not digits.isdecimal() or not valid_tax_id(digits):
            raise ValueError("Invalid tax number")
        self.tax_id = digits
        return self


class TaxProfileView(BaseModel):
    kind: Literal["business", "person"]
    tax_id: str | None
    legal_name: str
    email: str


class InvoiceInput(TaxDetails):
    save: bool = False


class InvoiceView(TaxProfileView):
    checkout_id: UUID
    status: Literal["requested", "issued"]
    amount_minor: int
    tax_minor: int
    currency: str
    requested_at: datetime
    number: str | None
    issued_at: datetime | None


class InvoiceContext(BaseModel):
    """Before asking: what would be invoiced and the details used last time."""
    available: bool
    service: str
    vehicle: str | None
    served_at: datetime
    timezone: str
    amount_minor: int
    tax_minor: int
    currency: str
    invoice: InvoiceView | None
    profile: TaxProfileView | None


class AdminInvoiceView(InvoiceView):
    customer_id: UUID
    customer_name: str


class AdminInvoicePage(BaseModel):
    items: list[AdminInvoiceView]
    total: int


class IssueInvoice(Input):
    number: Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^(?:E\d{12}|B\d{10})$")]
    pdf: Annotated[str, StringConstraints(min_length=8, max_length=7_000_000)]
