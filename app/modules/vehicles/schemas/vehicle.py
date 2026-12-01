from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, field_validator

from app.modules.auth.schemas.authentication import Input


class VehicleInput(Input):
    vehicle_class_id: UUID
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=80)]
    year: Annotated[int, Field(strict=True, ge=1886)]
    plate: Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^[A-Za-z0-9 -]{2,16}$")] | None = None

    @field_validator("year")
    @classmethod
    def valid_year(cls, value: int) -> int:
        if value > datetime.now(UTC).year + 1:
            raise ValueError("Vehicle model year is in the future")
        return value


class VehicleView(BaseModel):
    id: UUID
    vehicle_class_id: UUID
    name: str
    year: int
    plate: str | None


class VehicleModelView(BaseModel):
    id: UUID
    make: str
    model: str
    category: str
    category_code: str
    vehicle_class_id: UUID
    photo_url: str | None


class VehicleModelPage(BaseModel):
    items: list[VehicleModelView]
    next_cursor: UUID | None
