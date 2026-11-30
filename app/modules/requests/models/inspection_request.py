from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class InspectionRequest(Base):
    __tablename__ = "inspection_requests"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    quote_id: Mapped[UUID] = mapped_column(ForeignKey("quotes.id"), unique=True)
    company_id: Mapped[UUID] = mapped_column(ForeignKey("companies.id"))
    provider_name: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(24))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    cancelled_by_kind: Mapped[str | None] = mapped_column(String(8))
    cancellation_reason: Mapped[str | None] = mapped_column(String(250))

    __table_args__ = (
        CheckConstraint("status IN ('awaiting_assignment', 'confirmed', 'cancelled')",
                        name="ck_inspection_request_status"),
        CheckConstraint(
            "(status = 'cancelled' AND cancelled_at IS NOT NULL AND cancelled_by IS NOT NULL "
            "AND cancelled_by_kind IS NOT NULL AND cancelled_by_kind IN ('customer', 'company')) OR "
            "(status <> 'cancelled' AND cancelled_at IS NULL AND cancelled_by IS NULL "
            "AND cancelled_by_kind IS NULL AND cancellation_reason IS NULL)",
            name="ck_inspection_request_cancellation",
        ),
        Index("ix_inspection_requests_company_created", "company_id", "created_at", "id"),
    )
