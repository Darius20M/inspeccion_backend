from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class CheckoutPolicy(Base):
    __tablename__ = "checkout_policies"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    market_id: Mapped[UUID] = mapped_column(ForeignKey("markets.id"))
    service_type_id: Mapped[UUID] = mapped_column(ForeignKey("service_types.id"))
    vehicle_class_id: Mapped[UUID] = mapped_column(ForeignKey("vehicle_classes.id"))
    modality: Mapped[str] = mapped_column(String(8))
    version: Mapped[int]
    rules: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))

    __table_args__ = (
        UniqueConstraint("market_id", "service_type_id", "vehicle_class_id", "modality", "version",
                         name="uq_checkout_policy_version"),
        CheckConstraint("modality IN ('home', 'center') AND version > 0", name="ck_checkout_policy"),
    )


class DispatchProfile(Base):
    __tablename__ = "checkout_dispatch_profiles"

    provider_id: Mapped[UUID] = mapped_column(ForeignKey("providers.id"), primary_key=True)
    signals: Mapped[dict] = mapped_column(JSONB)
    updated_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CheckoutQuote(Base):
    __tablename__ = "checkout_quotes"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    customer_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    policy_id: Mapped[UUID] = mapped_column(ForeignKey("checkout_policies.id"))
    channel: Mapped[str] = mapped_column(String(10))
    timing: Mapped[str] = mapped_column(String(9))
    details: Mapped[dict] = mapped_column(JSONB)
    price: Mapped[dict] = mapped_column(JSONB)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)

    __table_args__ = (
        CheckConstraint("channel IN ('automatic', 'direct') AND timing IN ('now', 'scheduled')",
                        name="ck_checkout_quote_mode"),
    )


class Checkout(Base):
    __tablename__ = "checkouts"

    id: Mapped[UUID] = mapped_column(ForeignKey("checkout_quotes.id"), primary_key=True)
    request_id: Mapped[UUID | None] = mapped_column(ForeignKey("inspection_requests.id"), unique=True)
    status: Mapped[str] = mapped_column(String(20))
    meeting_address: Mapped[str | None] = mapped_column(String(240))
    next_action_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("status IN ('searching', 'awaiting_payment', 'awaiting_assignment', 'awaiting_customer', 'assigned', 'cancelled', 'unfulfilled')",
                        name="ck_checkout_status"),
        Index("ix_checkout_due", "next_action_at", postgresql_where=text("next_action_at IS NOT NULL")),
    )


class CheckoutOffer(Base):
    __tablename__ = "checkout_offers"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    checkout_id: Mapped[UUID] = mapped_column(ForeignKey("checkout_quotes.id"), index=True)
    booking_quote_id: Mapped[UUID] = mapped_column(ForeignKey("quotes.id"), unique=True)
    provider_id: Mapped[UUID] = mapped_column(ForeignKey("providers.id"), index=True)
    rank: Mapped[int]
    radius_index: Mapped[int]
    status: Mapped[str] = mapped_column(String(12))
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    details: Mapped[dict] = mapped_column(JSONB)

    __table_args__ = (
        UniqueConstraint("checkout_id", "provider_id", name="uq_checkout_offer_provider"),
        CheckConstraint("status IN ('queued', 'offered', 'accepted', 'declined', 'expired', 'withdrawn')",
                        name="ck_checkout_offer_status"),
        Index("uq_checkout_active_winner", "checkout_id", unique=True,
              postgresql_where=text("status = 'accepted'")),
    )
