"""What a customer keeps outside an appointment: notices, favorites, questions and invoices."""
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, LargeBinary, String, UniqueConstraint, false
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, deferred, mapped_column

from app.db.base import Base


class CustomerAlertSettings(Base):
    __tablename__ = "customer_alert_settings"

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    muted: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    email_reports: Mapped[bool] = mapped_column(default=False, server_default=false())


class CustomerFavorite(Base):
    __tablename__ = "customer_favorites"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    provider_id: Mapped[UUID | None] = mapped_column(ForeignKey("providers.id", ondelete="CASCADE"))
    workshop_id: Mapped[UUID | None] = mapped_column(ForeignKey("workshops.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("(provider_id IS NULL) <> (workshop_id IS NULL)", name="ck_customer_favorite_target"),
        UniqueConstraint("user_id", "provider_id", name="uq_customer_favorite_provider"),
        UniqueConstraint("user_id", "workshop_id", name="uq_customer_favorite_workshop"),
    )


class HelpCase(Base):
    """A question to support that is not about one appointment. Those live in booking_support_cases."""
    __tablename__ = "help_cases"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    category: Mapped[str] = mapped_column(String(12))
    description: Mapped[str] = mapped_column(String(1500))
    response: Mapped[str | None] = mapped_column(String(1500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("category IN ('report', 'payment', 'service', 'other')", name="ck_help_case_category"),
        CheckConstraint("(response IS NULL) = (resolved_at IS NULL)", name="ck_help_case_resolution"),
        Index("ix_help_cases_customer", "customer_id", "created_at"),
    )


class HelpCasePhoto(Base):
    __tablename__ = "help_case_photos"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    case_id: Mapped[UUID] = mapped_column(ForeignKey("help_cases.id", ondelete="CASCADE"), index=True)
    data: Mapped[bytes] = deferred(mapped_column(LargeBinary))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CustomerTaxProfile(Base):
    """The details a customer wants on the next invoice."""
    __tablename__ = "customer_tax_profiles"

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(8))
    tax_id: Mapped[str | None] = mapped_column(String(11))
    legal_name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(320))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (CheckConstraint("(kind = 'business') = (tax_id IS NOT NULL) AND kind IN ('business', 'person')",
                                      name="ck_customer_tax_profile_kind"),)


class Invoice(Base):
    """Asked by the customer, issued by the platform with the number of its fiscal receipt."""
    __tablename__ = "invoices"

    checkout_id: Mapped[UUID] = mapped_column(ForeignKey("checkouts.id"), primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(8))
    tax_id: Mapped[str | None] = mapped_column(String(11))
    legal_name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(320))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    tax_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    number: Mapped[str | None] = mapped_column(String(13), unique=True)
    issued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pdf: Mapped[bytes | None] = deferred(mapped_column(LargeBinary))

    __table_args__ = (
        CheckConstraint("(kind = 'business') = (tax_id IS NOT NULL) AND kind IN ('business', 'person')", name="ck_invoice_kind"),
        CheckConstraint("amount_minor > 0 AND tax_minor BETWEEN 0 AND amount_minor", name="ck_invoice_amount"),
        CheckConstraint("(number IS NULL) = (issued_at IS NULL) AND (number IS NULL) = (pdf IS NULL)", name="ck_invoice_issue"),
        Index("ix_invoices_requested", "requested_at"),
    )
