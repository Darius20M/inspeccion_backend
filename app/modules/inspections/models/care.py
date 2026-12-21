"""After-report records: the customer's care plan and verifiable share links."""
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, true
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

SHARE_AUDIENCES = ("buyer", "bank", "insurer")


class InspectionCarePlan(Base):
    __tablename__ = "inspection_care_plans"

    inspection_id: Mapped[UUID] = mapped_column(ForeignKey("inspections.id"), primary_key=True)
    reminders: Mapped[bool] = mapped_column(server_default=true())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class InspectionFindingProgress(Base):
    __tablename__ = "inspection_finding_progress"

    inspection_id: Mapped[UUID] = mapped_column(ForeignKey("inspections.id"), primary_key=True)
    field_key: Mapped[str] = mapped_column(String(40), primary_key=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reminded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("resolved_at IS NOT NULL OR reminded_at IS NOT NULL", name="ck_finding_progress_state"),
    )


class InspectionReportShare(Base):
    __tablename__ = "inspection_report_shares"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    inspection_id: Mapped[UUID] = mapped_column(ForeignKey("inspections.id"))
    report_id: Mapped[UUID] = mapped_column(ForeignKey("inspection_reports.id"))
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    # Only a SHA-256 of the bearer token is stored: the link cannot be rebuilt
    # from the database, so a leaked row does not expose a shared report.
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    audience: Mapped[str] = mapped_column(String(8))
    include_photos: Mapped[bool]
    show_vin: Mapped[bool]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    view_count: Mapped[int] = mapped_column(server_default="0")
    last_viewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(f"audience IN {SHARE_AUDIENCES}", name="ck_report_share_audience"),
        CheckConstraint("expires_at > created_at AND view_count >= 0", name="ck_report_share_window"),
        Index("ix_report_share_inspection", "inspection_id", "created_at"),
    )
