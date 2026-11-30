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


class InspectionReport(Base):
    __tablename__ = "inspection_reports"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    inspection_id: Mapped[UUID] = mapped_column(ForeignKey("inspections.id"))
    version: Mapped[int]
    status: Mapped[str] = mapped_column(String(8))
    attempts: Mapped[int]
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    size_bytes: Mapped[int | None]
    sha256: Mapped[str | None] = mapped_column(String(64))

    __table_args__ = (
        UniqueConstraint("inspection_id", "version", name="uq_inspection_report_version"),
        CheckConstraint("version > 0 AND attempts >= 0", name="ck_inspection_report_counts"),
        CheckConstraint("status IN ('pending', 'ready', 'failed')", name="ck_inspection_report_status"),
        CheckConstraint("(status = 'ready' AND ready_at IS NOT NULL AND size_bytes IS NOT NULL "
                        "AND sha256 IS NOT NULL) OR "
                        "(status <> 'ready' AND ready_at IS NULL AND size_bytes IS NULL AND sha256 IS NULL)",
                        name="ck_inspection_report_artifact"),
        Index("ix_inspection_report_pending", "next_attempt_at", postgresql_where=text("status = 'pending'")),
    )
