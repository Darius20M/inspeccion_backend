from typing import Annotated
from uuid import UUID

from pydantic import Field, StringConstraints, field_validator

from app.modules.auth.schemas.authentication import Input
from app.modules.availability.schemas.availability import WeeklyHours
from app.modules.catalog.schemas.service_type import Title
from app.modules.eligibility.schemas.coverage import Coordinates


PublicDirections = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)] | None


class CenterInput(Coordinates):
    name: Title
    address: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
    entrance_instructions: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)] | None = None
    public_entrance_instructions: PublicDirections = None
    capacity: Annotated[int, Field(ge=1, le=100, strict=True)]
    hours: WeeklyHours
    service_type_ids: Annotated[list[UUID], Field(min_length=1, max_length=40)]
    active: bool = True

    @field_validator("service_type_ids")
    @classmethod
    def check_unique(cls, ids: list[UUID]) -> list[UUID]:
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate services")
        return ids


class CenterView(CenterInput):
    id: UUID
    provider_id: UUID


class PublicCenterDirections(Input):
    public_entrance_instructions: PublicDirections
