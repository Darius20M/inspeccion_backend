from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    full_name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(254), unique=True)
    phone: Mapped[str | None] = mapped_column(String(16))
    password_hash: Mapped[str] = mapped_column(String(255))
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    active: Mapped[bool] = mapped_column(default=True)
    mfa_method: Mapped[str | None] = mapped_column(String(8))
    totp_secret: Mapped[str | None]
    totp_last_step: Mapped[int | None]

    __table_args__ = (
        UniqueConstraint("phone", name="uq_users_phone"),
        CheckConstraint("phone ~ '^[+][1-9][0-9]{6,14}$'", name="ck_users_phone_e164"),
        CheckConstraint("(mfa_method = 'totp' AND totp_secret IS NOT NULL) OR "
                        "((mfa_method IS NULL OR mfa_method = 'email') AND totp_secret IS NULL)",
                        name="ck_users_mfa_method"),
    )


class UserRole(Base):
    __tablename__ = "user_roles"

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    role: Mapped[str] = mapped_column(String(20), primary_key=True)
    status: Mapped[str] = mapped_column(String(12), default="active")
    # Only for PLATFORM_ADMIN. Null means every area.
    areas: Mapped[list[str] | None] = mapped_column(JSONB(none_as_null=True))

    __table_args__ = (
        CheckConstraint("role IN ('CUSTOMER', 'EVALUATOR', 'PLATFORM_ADMIN')", name="ck_user_roles_role"),
        CheckConstraint("status IN ('active', 'pending', 'suspended', 'rejected')", name="ck_user_roles_status"),
    )


class CustomerProfile(Base):
    __tablename__ = "customer_profiles"

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    phone: Mapped[str | None] = mapped_column(String(25))
    city: Mapped[str | None] = mapped_column(String(80))
    photo: Mapped[str | None] = mapped_column(Text)
