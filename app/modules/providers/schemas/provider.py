from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from app.modules.auth.schemas.authentication import Input
from app.modules.catalog.schemas.service_type import Title


class ProviderInput(Input):
    market_id: UUID
    display_name: Title
    active: bool = True


class ProviderView(BaseModel):
    id: UUID
    market_id: UUID
    kind: Literal["company", "independent"]
    display_name: str
    active: bool
