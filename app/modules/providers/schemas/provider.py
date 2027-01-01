from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from app.modules.auth.schemas.authentication import Input
from app.modules.catalog.schemas.service_type import Title
from app.modules.pricing.schemas.rate import Modality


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


class PublicProviderReview(BaseModel):
    stars: int
    comment: str
    date: date
    # What the company answered, for everyone to read.
    reply: str | None = None


class PublicProviderProfile(ProviderView):
    city: str | None
    bio: str | None
    photo: str | None
    rating: float | None
    rating_count: int
    completed_inspections: int
    experience_years: int | None
    service_languages: list[str]
    specialties: list[str]
    recent_reviews: list[PublicProviderReview]
    cover_url: str | None = None
    photo_urls: list[str] = []


class ProviderDirectoryCard(ProviderView):
    city: str | None
    photo: str | None
    rating: float | None
    rating_count: int
    modalities: list[Modality]
    base_minor: int | None
    currency: str


class ProviderDirectoryPage(BaseModel):
    items: list[ProviderDirectoryCard]
    next_cursor: UUID | None
