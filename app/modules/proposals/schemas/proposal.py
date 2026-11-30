from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from app.modules.auth.schemas.authentication import Input
from app.modules.pricing.schemas.rate import QuoteView


class SubmitProposal(Input):
    quote_id: UUID


class ProposalView(BaseModel):
    id: UUID
    request_id: UUID
    provider_name: str
    status: Literal["active", "accepted", "discarded", "expired", "unavailable", "closed"]
    price: QuoteView
    created_at: datetime
    expires_at: datetime
