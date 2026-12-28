"""What the customer does around a visit: share its tracking and prepare the vehicle."""
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, false, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

PREPARATION_ITEMS = ("keys", "registration", "space", "receiver")


class BookingJourneyShare(Base):
    __tablename__ = "booking_journey_shares"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    booking_id: Mapped[UUID] = mapped_column(ForeignKey("bookings.id", ondelete="CASCADE"), index=True)
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # The token is derived from the id with a server secret, so the owner can open the link again
    # while the database alone cannot rebuild it.
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    audience: Mapped[str] = mapped_column(String(8))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    view_count: Mapped[int] = mapped_column(default=0, server_default="0")
    last_viewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("audience IN ('seller', 'family')", name="ck_journey_share_audience"),
        CheckConstraint("view_count >= 0", name="ck_journey_share_views"),
        Index("uq_journey_share_active", "booking_id", "audience", unique=True,
              postgresql_where=text("revoked_at IS NULL")),
    )


class BookingPreparation(Base):
    __tablename__ = "booking_preparations"

    booking_id: Mapped[UUID] = mapped_column(ForeignKey("bookings.id", ondelete="CASCADE"), primary_key=True)
    keys: Mapped[bool] = mapped_column(default=False, server_default=false())
    registration: Mapped[bool] = mapped_column(default=False, server_default=false())
    space: Mapped[bool] = mapped_column(default=False, server_default=false())
    receiver: Mapped[bool] = mapped_column(default=False, server_default=false())
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
