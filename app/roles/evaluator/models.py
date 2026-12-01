from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, Float, ForeignKey, Index, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class SearchPresence(Base):
    __tablename__ = "evaluator_search_presence"

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    search_id: Mapped[UUID] = mapped_column(default=uuid4, unique=True)
    session_id: Mapped[UUID] = mapped_column(ForeignKey("auth_sessions.id", ondelete="CASCADE"))
    active: Mapped[bool] = mapped_column(default=False)
    latitude: Mapped[float] = mapped_column(Float)
    longitude: Mapped[float] = mapped_column(Float)
    radius_km: Mapped[int] = mapped_column(default=10)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    assignment: Mapped[dict | None] = mapped_column(JSONB)

    __table_args__ = (
        CheckConstraint("latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180", name="ck_evaluator_presence_position"),
        CheckConstraint("radius_km BETWEEN 1 AND 50", name="ck_evaluator_presence_radius"),
    )


class SocketTicket(Base):
    __tablename__ = "evaluator_socket_tickets"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    session_id: Mapped[UUID] = mapped_column(ForeignKey("auth_sessions.id", ondelete="CASCADE"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class TestSearchRequest(Base):
    """Explicit development fixtures; never represent customers, bookings or payments."""

    __tablename__ = "evaluator_test_requests"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    evaluator_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    customer_name: Mapped[str] = mapped_column(String(60))
    vehicle: Mapped[str] = mapped_column(String(100))
    latitude: Mapped[float] = mapped_column(Float)
    longitude: Mapped[float] = mapped_column(Float)
    amount_minor: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    declined: Mapped[bool] = mapped_column(default=False)

    __table_args__ = (
        CheckConstraint("latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180 AND amount_minor >= 0", name="ck_evaluator_test_request"),
        Index("ix_evaluator_test_inbox", "evaluator_id", "expires_at"),
    )
