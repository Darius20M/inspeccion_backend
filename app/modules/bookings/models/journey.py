from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class BookingJourney(Base):
    __tablename__ = "booking_journeys"

    booking_id: Mapped[UUID] = mapped_column(ForeignKey("bookings.id", ondelete="CASCADE"), primary_key=True)
    latitude: Mapped[float | None]
    longitude: Mapped[float | None]
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    departed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    arrived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("(latitude IS NULL) = (longitude IS NULL)", name="ck_journey_coordinate_pair"),
        CheckConstraint(
            "latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180 AND received_at IS NOT NULL",
            name="ck_journey_coordinate_bounds",
        ),
    )


class EvaluatorPresence(Base):
    __tablename__ = "evaluator_presence"

    evaluator_id: Mapped[UUID] = mapped_column(ForeignKey("evaluator_profiles.user_id", ondelete="CASCADE"), primary_key=True)
    cell_latitude: Mapped[float]
    cell_longitude: Mapped[float]
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
