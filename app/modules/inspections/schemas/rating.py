from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, field_validator

from app.modules.auth.schemas.authentication import Input


class InspectionRatingInput(Input):
    stars: Annotated[int, Field(strict=True, ge=1, le=5)]
    comment: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None

    @field_validator("comment")
    @classmethod
    def clean_comment(cls, value: str | None) -> str | None:
        if value and "\x00" in value:
            raise ValueError("El comentario contiene caracteres inválidos")
        return value or None


class InspectionRatingView(BaseModel):
    stars: int
    comment: str | None
    created_at: datetime


class EvaluatorRatingView(InspectionRatingView):
    booking_id: UUID


class EvaluatorRatingSummary(BaseModel):
    average: float | None
    count: int
    recent_comments: list[InspectionRatingView]
    recent_ratings: list[EvaluatorRatingView]


class CustomerRatingStatus(BaseModel):
    stars: int | None
