from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ScheduledRequest(Base):
    __tablename__ = "scheduled_requests"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    market_id: Mapped[UUID] = mapped_column(ForeignKey("markets.id"))
    service_type_id: Mapped[UUID] = mapped_column(ForeignKey("service_types.id"))
    vehicle_class_id: Mapped[UUID] = mapped_column(ForeignKey("vehicle_classes.id"))
    vehicle_description: Mapped[str] = mapped_column(String(100))
    latitude: Mapped[float]
    longitude: Mapped[float]
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    booking_id: Mapped[UUID | None] = mapped_column(ForeignKey("bookings.id"), unique=True)
    proposed_quote_id: Mapped[UUID | None] = mapped_column(ForeignKey("quotes.id"), unique=True)
    proposal_id: Mapped[UUID | None]
    evaluator_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"), index=True)
    cancelled_by: Mapped[str | None] = mapped_column(String(9))
