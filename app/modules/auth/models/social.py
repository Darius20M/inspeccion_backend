from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class SocialIdentity(Base):
    __tablename__ = "social_identities"

    provider: Mapped[str] = mapped_column(String(8), primary_key=True)
    subject: Mapped[str] = mapped_column(String(255), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)

    __table_args__ = (UniqueConstraint("user_id", "provider", name="uq_social_identity_user_provider"),)


class SocialAttempt(Base):
    __tablename__ = "social_attempts"

    state_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    proof_hash: Mapped[str] = mapped_column(String(64))
    provider: Mapped[str] = mapped_column(String(8))
    target: Mapped[str] = mapped_column(String(8))
    nonce: Mapped[str] = mapped_column(String(100))
    verifier: Mapped[str] = mapped_column(String(100))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    callback_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    subject: Mapped[str | None] = mapped_column(String(255))
    email: Mapped[str | None] = mapped_column(String(254))
    full_name: Mapped[str | None] = mapped_column(String(120))
    failed: Mapped[bool] = mapped_column(default=False)
    challenge_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    link_user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
