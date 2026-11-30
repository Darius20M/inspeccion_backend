from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

MAX_UPLOAD_BYTES = 8 * 1024 * 1024


class Evidence(Base):
    __tablename__ = "inspection_evidence"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    inspection_id: Mapped[UUID] = mapped_column(ForeignKey("inspections.id"), index=True)
    client_id: Mapped[UUID]
    source_mime: Mapped[str] = mapped_column(String(32))
    source_size: Mapped[int]
    source_sha256: Mapped[str] = mapped_column(String(64))
    caption: Mapped[str | None] = mapped_column(String(250))
    status: Mapped[str] = mapped_column(String(12))
    uploaded_size: Mapped[int | None]
    verified_sha256: Mapped[str | None] = mapped_column(String(64))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    upload_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    cleanup_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("inspection_id", "client_id", name="uq_evidence_client_id"),
        CheckConstraint(f"source_size BETWEEN 1 AND {MAX_UPLOAD_BYTES}", name="ck_evidence_source_size"),
        CheckConstraint("status IN ('uploading', 'verified', 'removed')", name="ck_evidence_status"),
        CheckConstraint("status <> 'verified' OR (verified_at IS NOT NULL AND uploaded_size IS NOT NULL "
                        "AND verified_sha256 IS NOT NULL)",
                        name="ck_evidence_verified"),
        Index("ix_evidence_cleanup", "cleanup_at", postgresql_where=text("cleanup_at IS NOT NULL")),
    )
