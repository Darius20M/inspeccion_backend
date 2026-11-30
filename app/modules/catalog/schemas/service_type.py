from typing import Annotated
from uuid import UUID

from pydantic import ConfigDict, Field, StringConstraints

from app.modules.auth.schemas.authentication import Input

Code = Annotated[str, StringConstraints(to_lower=True, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,39}$")]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class ServiceInput(Input):
    name: Title
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""
    default_duration_minutes: Annotated[int, Field(ge=5, le=480, strict=True)]
    active: bool = True


class VehicleClassInput(Input):
    name: Title
    active: bool = True


class ServiceView(ServiceInput):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    code: str


class VehicleClassView(VehicleClassInput):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    code: str
