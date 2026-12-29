from datetime import UTC, date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field, StringConstraints, model_validator

from app.modules.auth.schemas.authentication import Input
from app.modules.bookings.journey_status import JourneyStatus
from app.modules.eligibility.schemas.coverage import Coordinates
from app.modules.payments.schemas.payment import PendingPaymentOperation, TestCardCode
from app.modules.pricing.models.rate import MAX_BASE_MINOR, MAX_TRAVEL_PER_KM_MINOR
from app.modules.pricing.schemas.rate import Modality, QuoteCenter
from app.modules.requests.schemas.inspection_request import CancellationView, CancelRequest
from app.modules.vehicles.schemas.intelligence import VehicleDetails, VehicleVin
from app.modules.vehicles.schemas.vehicle import VehicleModelView

Bps = Annotated[int, Field(ge=0, le=10_000, strict=True)]
Amount = Annotated[int, Field(ge=0, le=MAX_BASE_MINOR, strict=True)]
Tag = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,39}$")]
Channel = Literal["automatic", "direct"]
Timing = Literal["now", "scheduled"]
MeetingAddress = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=240)]
SearchStage = Literal["exact", "nearby_center", "wider_radius", "wider_center", "next_slot", "unavailable"]


class Weights(Input):
    proximity: Bps
    reputation: Bps
    fulfillment: Bps
    availability: Bps
    experience: Bps
    fairness: Bps

    @model_validator(mode="after")
    def require_total(self):
        if sum(self.model_dump().values()) != 10_000:
            raise ValueError("Dispatch weights must sum to 10000 basis points")
        return self


class CancellationTerms(Input):
    grace_minutes: Annotated[int, Field(ge=5, le=60)] = 5
    assigned_bps: Annotated[int, Field(ge=0, le=1000)] = 1000
    en_route_bps: Annotated[int, Field(ge=0, le=2000)] = 2000
    arrived_bps: Annotated[int, Field(ge=0, le=3000)] = 3000
    started_bps: Annotated[int, Field(ge=0, le=5000)] = 5000
    scheduled_window_minutes: Annotated[int, Field(ge=15, le=1440)] = 60
    scheduled_bps: Annotated[int, Field(ge=0, le=1000)] = 1000
    cap_minor: Annotated[int, Field(gt=0, le=MAX_BASE_MINOR, strict=True)]
    provider_share_bps: Bps = 8000


class CancellationAcceptance(Input):
    policy_id: UUID


class CancellationPreview(BaseModel):
    fee_minor: int
    release_minor: int
    currency: str
    stage: str
    held_minor: int = 0
    grace_remaining_minutes: int | None = None
    home: bool | None = None
    scheduled: bool | None = None
    terms: CancellationTerms | None = None


class Rules(Input):
    base_minor: Annotated[int, Field(ge=1, le=MAX_BASE_MINOR, strict=True)]
    variation_bps: Bps
    commission_bps: Bps
    service_minor: Amount
    extras: dict[Tag, Amount] = Field(max_length=12)
    included_meters: Annotated[int, Field(ge=0, le=200_000, strict=True)]
    per_km_minor: Annotated[int, Field(ge=0, le=MAX_TRAVEL_PER_KM_MINOR, strict=True)]
    automatic_billable_meters: Annotated[int, Field(ge=0, le=200_000, strict=True)]
    enforce_home_coverage: bool = False
    tax_bps: Bps
    processing_bps: Bps
    processing_fixed_minor: Amount
    cancellation_window_minutes: Annotated[int, Field(ge=0, le=10_080)]
    cancellation_fee_bps: Bps
    cancellation: CancellationTerms | None = None
    duration_minutes: Annotated[int, Field(ge=5, le=480)]
    now_lead_minutes: Annotated[int, Field(ge=1, le=120)]
    search_minutes: Annotated[int, Field(ge=1, le=180)]
    round_seconds: Annotated[int, Field(ge=5, le=900)]
    round_size: Annotated[int, Field(ge=1, le=10)]
    radii_km: list[Annotated[int, Field(ge=1, le=200, strict=True)]] = Field(min_length=1, max_length=8)
    weights: Weights
    required_capabilities: set[Tag] = Field(max_length=32)
    required_technician_capabilities: set[Tag] = Field(default_factory=set, max_length=32)

    @model_validator(mode="after")
    def validate_radii(self):
        if self.radii_km != sorted(set(self.radii_km)):
            raise ValueError("Dispatch radii must be unique and increasing")
        if self.round_seconds >= 60 * min(self.search_minutes, self.now_lead_minutes):
            raise ValueError("A dispatch round must fit inside the search and immediate booking window")
        if self.automatic_billable_meters > self.radii_km[-1] * 1000:
            raise ValueError("The automatic travel reference must fit inside the largest radius")
        return self


class TechnicianCapabilities(Input):
    capabilities: set[Tag] = Field(max_length=64)


class ProfileInput(TechnicianCapabilities):
    reputation_bps: Bps
    fulfillment_bps: Bps
    experience_bps: Bps


class SearchInput(Input):
    market_id: UUID
    service_type_id: UUID
    vehicle_class_id: UUID
    modality: Modality
    timing: Timing
    starts_at: AwareDatetime | None = None
    location: Coordinates

    @model_validator(mode="after")
    def validate_time(self):
        if (self.timing == "scheduled") != (self.starts_at is not None):
            raise ValueError("Scheduled service requires starts_at. Immediate service uses server time.")
        return self


class CheckoutInput(SearchInput):
    channel: Channel
    provider_id: UUID | None = None
    center_id: UUID | None = None
    vehicle_description: Annotated[str, Field(min_length=1, max_length=100)] | None = None
    vehicle_model_id: UUID | None = None
    vehicle_year: Annotated[int, Field(strict=True, ge=1886)] | None = None
    vin: VehicleVin | None = None
    vehicle_details: VehicleDetails | None = None
    meeting_address: MeetingAddress | None = None
    extras: set[Tag] = Field(default_factory=set, max_length=12)

    @model_validator(mode="after")
    def validate_provider(self):
        if (self.channel == "direct") != (self.provider_id is not None):
            raise ValueError("Direct booking requires a provider")
        if self.center_id is not None and self.modality != "center":
            raise ValueError("A selected center requires center service")
        if (self.vehicle_model_id is None) != (self.vehicle_year is None):
            raise ValueError("Vehicle model and year must be provided together")
        if self.vehicle_year is not None and self.vehicle_year > datetime.now(UTC).year + 1:
            raise ValueError("Invalid model year")
        return self


class GuidedSearchInput(SearchInput):
    channel: Channel
    company_only: bool = False

    @model_validator(mode="after")
    def validate_company_filter(self):
        if self.company_only and self.channel != "direct":
            raise ValueError("Company-only searches use direct selection")
        return self


class ProviderSlotsInput(Input):
    market_id: UUID
    service_type_id: UUID
    vehicle_class_id: UUID
    modality: Modality
    day: date
    location: Coordinates
    center_id: UUID | None = None

    @model_validator(mode="after")
    def validate_center(self):
        if (self.center_id is not None) != (self.modality == "center"):
            raise ValueError("Center service requires a selected center")
        return self


class ProviderSlotsView(BaseModel):
    day: date
    first_day: date
    last_day: date
    starts_at: list[AwareDatetime]


class CustomerPrice(BaseModel):
    currency: str
    base_minor: int
    travel_minor: int
    service_minor: int
    extras: dict[str, int]
    tax_minor: int
    total_minor: int
    billable_meters: int


class PriceView(CustomerPrice):
    commission_minor: int
    processing_minor: int
    provider_net_minor: int
    platform_net_minor: int


class ProposalCheckoutInput(Input):
    extras: set[Tag] = Field(default_factory=set, max_length=12)


class Confirmation(Input):
    payment_method: Literal["sim_approved", "sim_mastercard", "sim_declined", "paypal_sandbox", "dlocal_go_sandbox", "pay_later"] | TestCardCode
    meeting_address: MeetingAddress | None = None


class Acceptance(Input):
    evaluator_id: UUID | None = None


class CheckoutCancellation(CancelRequest):
    pending_only: bool = False
    accepted_fee_minor: Amount | None = None


class SimulationReconciliation(Input):
    reference: UUID
    captured_minor: Annotated[int, Field(ge=0, le=10_000_000_000, strict=True)]
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]


class LocationOption(BaseModel):
    provider_id: UUID
    provider_name: str
    company_id: UUID | None
    center_id: UUID | None
    center: QuoteCenter | None
    distance_meters: int


class GuidedSearchOption(LocationOption):
    reputation_bps: int | None
    experience_bps: int | None
    fulfillment_bps: int | None
    available_evaluators: int
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    price: CustomerPrice
    quote_input: CheckoutInput


class GuidedSearchView(BaseModel):
    stage: SearchStage
    options: list[GuidedSearchOption]
    map_areas: list[Coordinates] = Field(default_factory=list)


class CheckoutQuoteView(BaseModel):
    map_areas: list[Coordinates] = Field(default_factory=list)
    id: UUID
    channel: str
    timing: str
    starts_at: datetime
    expires_at: datetime
    price: CustomerPrice
    price_is_maximum: bool = False
    cardnet_qa_available: bool = False
    paypal_sandbox_available: bool = False
    dlocal_go_sandbox_available: bool = False
    simulated_payment_available: bool = False
    scheduled_payment_available: bool = False
    primary_card_provider: Literal["simulated", "dlocal_go_sandbox"] = "simulated"
    policy_version: int
    duration_minutes: int
    cancellation_window_minutes: int
    cancellation_fee_bps: int
    cancellation_policy_id: UUID | None = None
    cancellation_terms: CancellationTerms | None = None
    location_options: list[LocationOption]


class PaymentView(BaseModel):
    mode: Literal["simulated", "paypal_sandbox", "dlocal_go_sandbox"]
    status: str
    reference: UUID
    amount_minor: int
    captured_minor: int
    currency: str
    reconciled_at: datetime | None


class RetryCatalogEntry(BaseModel):
    id: UUID
    name: str


class RetryMarket(RetryCatalogEntry):
    timezone: str


class ScheduleRetry(BaseModel):
    vehicle: VehicleModelView
    year: int
    market: RetryMarket
    service: RetryCatalogEntry
    vin: VehicleVin | None = None
    vehicle_details: VehicleDetails | None = None


class CheckoutView(CheckoutQuoteView):
    modality: Modality
    location: Coordinates | None = None
    meeting_address: MeetingAddress | None = None
    vehicle_description: str | None = None
    status: Literal["searching", "awaiting_payment", "awaiting_assignment", "awaiting_customer", "assigned", "cancelled", "unfulfilled"]
    request_id: UUID | None
    booking_id: UUID | None
    assignment_deadline: datetime
    payment: PaymentView | None
    pending_evaluator: dict | None = None
    route: dict | None = None
    replacing: bool = False
    schedule_retry: ScheduleRetry | None = None


class PendingCheckoutView(BaseModel):
    id: UUID
    starts_at: datetime
    vehicle_description: str | None = None
    vehicle_photo_url: str | None = None
    status: Literal["searching", "awaiting_assignment"]


class CustomerCheckoutFields(BaseModel):
    id: UUID
    starts_at: datetime
    timezone: str
    vehicle_description: str | None
    vehicle_photo_url: str | None = None
    service: str
    market: str
    modality: Modality
    amount_minor: int
    price_is_maximum: bool = False
    currency: str
    booking_id: UUID | None
    evaluator_name: str | None
    center: QuoteCenter | None
    payment_opens_at: datetime | None = None
    payment_deadline: datetime | None = None
    payment_options: list[Literal["paypal_sandbox", "dlocal_go_sandbox"]] = Field(default_factory=list)


class ScheduledCheckoutView(CustomerCheckoutFields):
    status: Literal["pending", "awaiting_customer", "assigned", "cancelled", "unfulfilled", "completed"]


class ActivityPaymentView(BaseModel):
    mode: Literal["simulated", "paypal_sandbox", "dlocal_go_sandbox"] = "simulated"
    status: Literal["authorized", "captured", "released", "refunded"]
    amount_minor: int
    captured_minor: int
    currency: str
    occurred_at: datetime | None = None
    pending_operation: PendingPaymentOperation | None = None


class ActivityCheckoutView(CustomerCheckoutFields):
    timing: Timing
    status: Literal["pending", "searching", "awaiting_customer", "assigned", "cancelled", "unfulfilled", "completed"]
    request_id: UUID | None
    inspection_in_progress: bool = False
    journey_status: JourneyStatus | None = None
    journey_status_at: datetime | None = None
    vehicle_category: str | None = None
    payment_summary: ActivityPaymentView | None = None
    updated_at: datetime | None = None


class ActivityCheckoutDetailView(ActivityCheckoutView):
    location: Coordinates | None = None
    meeting_address: str | None
    provider_name: str | None
    cancellation: CancellationView | None
    inspection_id: UUID | None


class ScheduledCheckoutOfferView(BaseModel):
    id: UUID
    starts_at: datetime
    timezone: str
    vehicle_description: str | None
    service: str
    market: str
    status: Literal["published", "awaiting_customer", "accepted"]
    amount_minor: int
    currency: str
    booking_id: UUID | None
    can_withdraw: bool
    modality: Literal["home", "center"] | None = None
    place_name: str | None = None
    customer_name: str | None = None
