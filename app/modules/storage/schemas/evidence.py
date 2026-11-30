from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints

from app.modules.auth.schemas.authentication import Input
from app.modules.storage.models.evidence import MAX_UPLOAD_BYTES

PhotoMime = Literal["image/jpeg", "image/png", "image/webp"]


class UploadEvidence(Input):
    client_id: UUID
    content_type: PhotoMime
    size_bytes: Annotated[int, Field(strict=True, ge=1, le=MAX_UPLOAD_BYTES)]
    sha256: Annotated[str, StringConstraints(to_lower=True, pattern=r"^[a-fA-F0-9]{64}$")]
    caption: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=250)] | None = None


class UploadGrant(BaseModel):
    evidence_id: UUID
    status: Literal["uploading", "verified"]
    upload_url: str | None
    headers: dict[str, str]
    expires_at: datetime | None


class EvidenceView(BaseModel):
    id: UUID
    client_id: UUID
    caption: str | None
    status: Literal["uploading", "verified"]
    size_bytes: int
    content_type: PhotoMime
    sha256: str
    download_url: str | None
    expires_at: datetime | None
