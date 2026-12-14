from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, BeforeValidator, Field, StringConstraints

from app.modules.auth.schemas.authentication import Input
from app.modules.vehicles.schemas.vehicle import VehicleModelView

def normalize_vin(value):
    return value.strip().upper() if isinstance(value, str) else value


VehicleVin = Annotated[str, StringConstraints(pattern=r"^[A-HJ-NPR-Z0-9]{17}$"), BeforeValidator(normalize_vin)]
VehicleDetail = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class VehicleDetails(Input):
    trim: VehicleDetail | None = None
    body: VehicleDetail | None = None
    fuel: VehicleDetail | None = None
    engine: VehicleDetail | None = None
    transmission: VehicleDetail | None = None
    drive: VehicleDetail | None = None


class VinLookup(Input):
    vin: VehicleVin


class VehicleFact(BaseModel):
    label: str
    value: str
    reference: str | None = None


class VehicleRating(BaseModel):
    label: str
    stars: int


class VehicleRecall(BaseModel):
    code: str
    component: str
    year: int | None = None
    summary: str | None = None
    risk: str | None = None
    remedy: str | None = None
    superseded_by: str | None = None
    system: str | None = None


class ComplaintCount(BaseModel):
    component: str
    count: int
    system: str | None = None


class VehicleFinding(BaseModel):
    component: str
    recall_codes: list[str]
    complaints: int | None = None
    result: Literal["pass", "fail", "unverified"]


VehicleCheckResult = Literal["pass", "fail", "unverified"]


class SuggestedVehicleCheck(BaseModel):
    key: str
    component: str
    recall_codes: list[str]
    complaints: int | None = None


class VehicleIntelligence(BaseModel):
    vin: VehicleVin
    checked_at: AwareDatetime
    make: str
    model: str
    year: int | None = None
    details: VehicleDetails
    identity: list[VehicleFact]
    specifications: list[VehicleFact]
    factory_equipment: list[VehicleFact]
    ratings: list[VehicleRating]
    rating_variant: str | None = None
    consumption: list[VehicleFact]
    tire_reference: list[VehicleFact] = Field(default_factory=list)
    checksum_valid: bool | None = None
    recalls: list[VehicleRecall]
    recall_check_url: str | None = None
    complaints: list[ComplaintCount]
    photo_url: str | None = None
    photo_reference: str | None = None
    sources: list[str]
    recommendations: list[SuggestedVehicleCheck] = Field(default_factory=list)


class VinLookupView(BaseModel):
    status: Literal["found", "invalid", "no_data", "unavailable"]
    intelligence: VehicleIntelligence | None = None
    catalog_model: VehicleModelView | None = None
