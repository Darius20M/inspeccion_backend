from datetime import date, datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKey, Index, LargeBinary, String, false
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, deferred, mapped_column

from app.db.base import Base


class CompanyImage(Base):
    """Logo, portada y fotos del local. Son públicas: las ve cualquier cliente."""
    __tablename__ = "company_images"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(8))
    data: Mapped[bytes] = deferred(mapped_column(LargeBinary))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("kind IN ('logo', 'cover', 'photo')", name="ck_company_image_kind"),
        Index("ix_company_images_company", "company_id", "kind", "created_at"),
    )


class CompanyPayoutAccount(Base):
    __tablename__ = "company_payout_accounts"

    company_id: Mapped[UUID] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True)
    id: Mapped[UUID] = mapped_column(unique=True, default=uuid4)
    bank: Mapped[str] = mapped_column(String(80))
    holder: Mapped[str] = mapped_column(String(120))
    account_type: Mapped[str] = mapped_column(String(8))
    last4: Mapped[str] = mapped_column(String(4))
    encrypted_number: Mapped[str | None] = mapped_column(String(255))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("account_type IN ('savings', 'checking') AND last4 ~ '^[0-9]{4}$'", name="ck_company_payout_account"),
    )


class CompanyAlertSettings(Base):
    """Qué avisos quiere cada persona que gestiona la empresa y hasta cuándo los leyó."""
    __tablename__ = "company_alert_settings"

    company_id: Mapped[UUID] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    muted: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    daily_email: Mapped[bool] = mapped_column(default=False, server_default=false())
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_email_on: Mapped[date | None] = mapped_column(Date)


class CompanyChatRead(Base):
    __tablename__ = "company_chat_reads"

    booking_id: Mapped[UUID] = mapped_column(ForeignKey("bookings.id", ondelete="CASCADE"), primary_key=True)
    read_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
