from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class WalletPassInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["vehicle", "evaluator", "company"]
    booking_id: UUID | None = None
    company_id: UUID | None = None

    @model_validator(mode="after")
    def one_subject(self):
        if (self.kind == "vehicle") != (self.booking_id is not None) or (self.kind == "company") != (self.company_id is not None):
            raise ValueError("The subject does not match the kind of card")
        return self


class WalletPassView(BaseModel):
    id: UUID
    kind: Literal["vehicle", "evaluator", "company"]
    # Every report of the vehicle that the card covers.
    booking_ids: list[UUID] = []
    company_id: UUID | None = None


class WalletOverview(BaseModel):
    apple: bool
    google: bool
    passes: list[WalletPassView]


class IssuedWalletPass(BaseModel):
    card: WalletPassView = Field(serialization_alias="pass")
    apple_url: str | None
    google_url: str | None


class AppleRegistration(BaseModel):
    pushToken: str = Field(pattern=r"^[0-9a-fA-F]{32,200}$")
