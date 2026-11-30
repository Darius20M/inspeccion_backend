from itertools import pairwise
from typing import Annotated
from uuid import UUID

from pydantic import AfterValidator, Field, model_validator

from app.modules.auth.schemas.authentication import Input


class HoursWindow(Input):
    weekday: Annotated[int, Field(ge=0, le=6, strict=True)]
    start_minute: Annotated[int, Field(ge=0, le=1439, strict=True)]
    end_minute: Annotated[int, Field(ge=1, le=1440, strict=True)]

    @model_validator(mode="after")
    def check_times(self):
        if self.start_minute >= self.end_minute:
            raise ValueError("Weekday interval must end after it starts")
        return self


def normalize_hours(hours: list[HoursWindow]) -> list[HoursWindow]:
    ordered = sorted(hours, key=lambda item: (item.weekday, item.start_minute))
    for previous, current in pairwise(ordered):
        if previous.weekday == current.weekday and previous.end_minute > current.start_minute:
            raise ValueError("Weekday intervals cannot overlap")
    return ordered


WeeklyHours = Annotated[list[HoursWindow], Field(max_length=56), AfterValidator(normalize_hours)]


class AvailabilityInput(Input):
    company_id: UUID | None = None
    hours: WeeklyHours
