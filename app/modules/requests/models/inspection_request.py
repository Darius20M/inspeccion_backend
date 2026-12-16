from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, false
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class InspectionRequest(Base):
    __tablename__ = "inspection_requests"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    quote_id: Mapped[UUID | None] = mapped_column(ForeignKey("quotes.id"), unique=True)
    company_id: Mapped[UUID | None] = mapped_column(ForeignKey("companies.id"))
    provider_name: Mapped[str | None] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(24))
    scheduled_publication: Mapped[bool] = mapped_column(server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    cancelled_by_kind: Mapped[str | None] = mapped_column(String(9))
    cancellation_reason: Mapped[str | None] = mapped_column(String(250))
    cancellation_review: Mapped[dict | None] = mapped_column(JSONB)

    __table_args__ = (
        CheckConstraint(
            "(company_id IS NOT NULL AND quote_id IS NOT NULL AND provider_name IS NOT NULL "
            "AND status IN ('awaiting_assignment', 'confirmed', 'cancelled')) OR "
            "(company_id IS NULL AND ((quote_id IS NULL AND provider_name IS NULL "
            "AND status IN ('collecting', 'expired', 'cancelled')) OR "
            "(quote_id IS NOT NULL AND provider_name IS NOT NULL AND status IN ('confirmed', 'cancelled'))))",
            name="ck_inspection_request_channel",
        ),
        CheckConstraint(
            "(status = 'cancelled' AND cancelled_at IS NOT NULL AND cancelled_by_kind IS NOT NULL AND "
            "((cancelled_by IS NOT NULL AND cancelled_by_kind IN ('customer', 'company', 'evaluator')) OR "
            "(cancelled_by IS NULL AND cancelled_by_kind = 'system'))) OR "
            "(status <> 'cancelled' AND cancelled_at IS NULL AND cancelled_by IS NULL "
            "AND cancelled_by_kind IS NULL AND cancellation_reason IS NULL)",
            name="ck_inspection_request_cancellation",
        ),
        Index("ix_inspection_requests_company_created", "company_id", "created_at", "id"),
    )
