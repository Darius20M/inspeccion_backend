from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, Float, ForeignKey, String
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
    scope: Mapped[str] = mapped_column(String(10), server_default="evaluator")

    __table_args__ = (CheckConstraint("scope IN ('evaluator', 'customer')", name="ck_socket_ticket_scope"),)
