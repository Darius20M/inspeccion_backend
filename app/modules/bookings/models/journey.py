from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Uuid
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
    travel_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    travel_start_distance_m: Mapped[int | None]
    arrival_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    replacement_checkout_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("checkouts.id", name="fk_journey_replacement_checkout", ondelete="SET NULL"), index=True,
    )

    __table_args__ = (
        CheckConstraint("(latitude IS NULL) = (longitude IS NULL)", name="ck_journey_coordinate_pair"),
        CheckConstraint(
            "latitude IS NULL OR (latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180 "
            "AND received_at IS NOT NULL)",
            name="ck_journey_coordinate_bounds",
        ),
    )


class EvaluatorPresence(Base):
    __tablename__ = "evaluator_presence"

    evaluator_id: Mapped[UUID] = mapped_column(ForeignKey("evaluator_profiles.user_id", ondelete="CASCADE"), primary_key=True)
    cell_latitude: Mapped[float]
    cell_longitude: Mapped[float]
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class BookingMessage(Base):
    __tablename__ = "booking_messages"

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True, default=uuid4)
    booking_id: Mapped[UUID] = mapped_column(ForeignKey("bookings.id", ondelete="CASCADE"))
    sender_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    body: Mapped[str] = mapped_column(String(2000))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("length(trim(body)) BETWEEN 1 AND 2000", name="ck_booking_message_body"),
        Index("ix_booking_messages_booking_created", "booking_id", "created_at", "id"),
    )
