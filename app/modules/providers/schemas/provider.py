from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from app.modules.auth.schemas.authentication import Input
from app.modules.catalog.schemas.service_type import Title


class ProviderInput(Input):
    market_id: UUID
    display_name: Title
    active: bool = True


class IndependentProviderInput(ProviderInput):
    accept_any_request: bool | None = None


ProviderKind = Literal["company", "independent"]


class ProviderView(BaseModel):
    id: UUID
    market_id: UUID
    kind: ProviderKind
    display_name: str
    active: bool


class IndependentProviderView(ProviderView):
    accept_any_request: bool


class PublicProviderProfile(ProviderView):
    city: str | None
    bio: str | None
    photo: str | None
    rating: float | None
    rating_count: int
