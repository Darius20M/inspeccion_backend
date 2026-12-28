from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, SmallInteger, String, Uuid, false
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class PushDevice(Base):
    __tablename__ = "push_devices"

    token: Mapped[str] = mapped_column(String(255), primary_key=True)
    installation_id: Mapped[UUID] = mapped_column(Uuid, index=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    session_id: Mapped[UUID] = mapped_column(ForeignKey("auth_sessions.id", ondelete="CASCADE"))
    journey_card: Mapped[bool] = mapped_column(default=False, server_default=false())
    journey_vehicle: Mapped[bool] = mapped_column(default=False, server_default=false())
    # Highest card design the installed app can draw. Older builds keep the ordinary notices.
    card_version: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    journey_result: Mapped[bool] = mapped_column(default=False, server_default=false())
    activity_token: Mapped[str | None] = mapped_column(String(400))
    activity_language: Mapped[str | None] = mapped_column(String(2))
    activity_assets: Mapped[str | None] = mapped_column(String(400))


class JourneyActivity(Base):
    """Tarjeta abierta en un iPhone. Conserva el canal aunque el dispositivo se retire, para poder cerrarlo en Apple."""
    __tablename__ = "journey_activities"

    device: Mapped[str] = mapped_column(String(255), primary_key=True)
    # A booking, a checkout that is still searching or an offer.
    target_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    channel_id: Mapped[str] = mapped_column(String(64))
    started: Mapped[bool] = mapped_column(default=False, server_default=false())
    ended: Mapped[bool] = mapped_column(default=False, server_default=false())
    close_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class PushDelivery(Base):
    __tablename__ = "push_deliveries"

    token: Mapped[str] = mapped_column(ForeignKey("push_devices.token", ondelete="CASCADE"), primary_key=True)
    event_key: Mapped[str] = mapped_column(String(120), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(Uuid)
    kind: Mapped[str] = mapped_column(String(32))
    target_id: Mapped[UUID] = mapped_column(Uuid)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    next_attempt: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    attempts: Mapped[int] = mapped_column(default=0)
    ticket: Mapped[str | None] = mapped_column(String(100))
