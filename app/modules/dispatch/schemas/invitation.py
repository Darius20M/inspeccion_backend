from datetime import datetime
from uuid import UUID

from pydantic import BaseModel

from app.modules.pricing.schemas.rate import Modality


class InvitationView(BaseModel):
    id: UUID
    request_id: UUID
    market_id: UUID
    service_type_id: UUID
    vehicle_class_id: UUID
    provider_id: UUID
    center_id: UUID | None
    modality: Modality
    starts_at: datetime
    expires_at: datetime
