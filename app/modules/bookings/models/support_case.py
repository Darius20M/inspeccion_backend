from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class BookingSupportCase(Base):
    __tablename__ = "booking_support_cases"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    booking_id: Mapped[UUID] = mapped_column(ForeignKey("bookings.id"))
    # Empty when the customer opened it.
    company_id: Mapped[UUID | None] = mapped_column(ForeignKey("companies.id"))
    category: Mapped[str] = mapped_column(String(12))
    description: Mapped[str] = mapped_column(String(1500))
    response: Mapped[str | None] = mapped_column(String(1500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("category IN ('report', 'payment', 'service', 'other')", name="ck_booking_support_category"),
        CheckConstraint("(response IS NULL) = (resolved_at IS NULL)", name="ck_booking_support_resolution"),
        Index("ix_booking_support_booking_created", "booking_id", "created_at", "id"),
        Index("ix_booking_support_created", "created_at", "id"),
    )
