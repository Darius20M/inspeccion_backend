import re
from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

from app.modules.auth.schemas.authentication import Input

PRIVATE_COMMENT_DATA = re.compile(
    r"[^\s@]+@[^\s@]+|(?<!\w)\+?(?:\d[ ()/.-]?){7,}\d(?!\w)|\b[A-HJ-NPR-Z0-9]{17}\b",
    re.IGNORECASE,
)


class InspectionRatingInput(Input):
    stars: Annotated[int, Field(strict=True, ge=1, le=5)]
    comment: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None
    publish_comment: bool = False

    @field_validator("comment")
    @classmethod
    def clean_comment(cls, value: str | None) -> str | None:
        if value and "\x00" in value:
            raise ValueError("El comentario contiene caracteres inválidos")
        return value or None

    @model_validator(mode="after")
    def check_public_comment(self):
        if self.publish_comment and (not self.comment or PRIVATE_COMMENT_DATA.search(self.comment)):
            raise ValueError("El comentario público debe tener texto y no puede incluir datos de contacto ni VIN")
        return self


class InspectionRatingView(BaseModel):
    stars: int
    comment: str | None
    created_at: datetime
    publish_comment: bool = False


class EvaluatorRatingView(InspectionRatingView):
    booking_id: UUID


class EvaluatorRatingSummary(BaseModel):
    average: float | None
    count: int
    recent_comments: list[InspectionRatingView]
    recent_ratings: list[EvaluatorRatingView]


class CustomerRatingStatus(BaseModel):
    stars: int | None
