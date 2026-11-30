from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.modules.auth.schemas.authentication import Input
from app.modules.catalog.schemas.service_type import Title
from app.modules.pricing.models.rate import MAX_TRAVEL_PER_KM_MINOR

Country = Annotated[str, StringConstraints(to_upper=True, pattern=r"^[A-Za-z]{2}$")]
Currency = Annotated[str, StringConstraints(to_upper=True, pattern=r"^[A-Za-z]{3}$")]


class TravelPolicyInput(Input):
    included_meters: Annotated[int, Field(ge=0, le=200_000, strict=True)]
    per_km_minor: Annotated[int, Field(ge=0, le=MAX_TRAVEL_PER_KM_MINOR, strict=True)]
    tax_bps: Annotated[int, Field(ge=0, le=10_000, strict=True)] = 0


class MarketCreate(Input):
    name: Title
    currency: Currency
    timezone: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    active: bool = True
    estimate_min_samples: Annotated[int, Field(ge=2, le=12, strict=True)] = 3
    travel_policy: TravelPolicyInput

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("Expected an IANA timezone") from None
        return value


class MarketUpdate(Input):
    name: Title
    active: bool
    estimate_min_samples: Annotated[int, Field(ge=2, le=12, strict=True)]


class MarketView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    country_code: str
    code: str
    name: str
    currency: str
    timezone: str
    active: bool
    estimate_min_samples: int
    policy_version: int


class TravelPolicyView(TravelPolicyInput):
    model_config = ConfigDict(from_attributes=True)
    market_id: UUID
    version: int
