from typing import Annotated

from pydantic import Field

from app.modules.auth.schemas.authentication import Input


class Coordinates(Input):
    latitude: Annotated[float, Field(ge=-90, le=90, allow_inf_nan=False, strict=True)]
    longitude: Annotated[float, Field(ge=-180, le=180, allow_inf_nan=False, strict=True)]


class CoverageInput(Coordinates):
    max_drive_meters: Annotated[int, Field(ge=100, le=200_000, strict=True)]
