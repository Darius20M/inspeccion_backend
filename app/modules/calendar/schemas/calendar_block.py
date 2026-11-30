from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, model_validator

from app.modules.auth.schemas.authentication import Input


class CalendarBlockInput(Input):
    starts_at: AwareDatetime
    ends_at: AwareDatetime

    @model_validator(mode="after")
    def validate_interval(self):
        if self.starts_at >= self.ends_at:
            raise ValueError("Interval must end after it starts")
        return self


class CalendarBlockView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    status: str
