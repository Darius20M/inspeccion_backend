from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Numeric, String, UniqueConstraint, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class CustomerTestCard(Base):
    __tablename__ = "customer_test_cards"

    customer_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    card_code: Mapped[str] = mapped_column(String(32), primary_key=True)


class CardnetQAAttempt(Base):
    __tablename__ = "cardnet_qa_attempts"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    quote_id: Mapped[UUID] = mapped_column(ForeignKey("checkout_quotes.id"), unique=True)
    status: Mapped[str] = mapped_column(String(16))
    session_id: Mapped[str] = mapped_column(String(100))
    encrypted_session_key: Mapped[str | None] = mapped_column(String(512))
    transaction_number: Mapped[str] = mapped_column(String(6))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    response_code: Mapped[str | None] = mapped_column(String(2))

    __table_args__ = (
        CheckConstraint("status IN ('pending', 'authorized', 'declined', 'unverified')", name="ck_cardnet_qa_status"),
    )


class CardnetQAAccount(Base):
    __tablename__ = "cardnet_qa_accounts"

    customer_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    gateway_customer_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    default_profile_id: Mapped[int | None] = mapped_column(BigInteger)


class CardnetQACard(Base):
    __tablename__ = "cardnet_qa_cards"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    customer_id: Mapped[UUID] = mapped_column(ForeignKey("cardnet_qa_accounts.customer_id", ondelete="CASCADE"))
    gateway_profile_id: Mapped[int] = mapped_column(BigInteger)
    encrypted_token: Mapped[str] = mapped_column(String(512))
    brand: Mapped[str] = mapped_column(String(24))
    last4: Mapped[str] = mapped_column(String(4))
    expiry_month: Mapped[int]
    expiry_year: Mapped[int]
    enabled: Mapped[bool]

    __table_args__ = (
        UniqueConstraint("customer_id", "gateway_profile_id", name="uq_cardnet_qa_card_profile"),
        CheckConstraint("expiry_month BETWEEN 1 AND 12", name="ck_cardnet_qa_card_month"),
    )


class PayPalSandboxOrder(Base):
    __tablename__ = "paypal_sandbox_orders"

    quote_id: Mapped[UUID] = mapped_column(ForeignKey("checkout_quotes.id", ondelete="CASCADE"), primary_key=True)
    order_id: Mapped[str] = mapped_column(String(64), unique=True)
    approval_url: Mapped[str] = mapped_column(String(512))
    usd_minor: Mapped[int] = mapped_column(BigInteger)
    dop_per_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    authorization_id: Mapped[str | None] = mapped_column(String(64))
    capture_id: Mapped[str | None] = mapped_column(String(64))
    release_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    release_fee_minor: Mapped[int | None] = mapped_column(BigInteger)


class Payment(Base):
    __tablename__ = "checkout_payments"

    checkout_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("checkouts.id"), primary_key=True)
    status: Mapped[str] = mapped_column(String(16))
    mode: Mapped[str] = mapped_column(String(24), default="simulated", server_default="simulated")
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    captured_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    provider_id: Mapped[UUID | None] = mapped_column(ForeignKey("providers.id"), index=True)
    reference: Mapped[UUID] = mapped_column(default=uuid4, unique=True)
    method_brand: Mapped[str | None] = mapped_column(String(16))
    method_last4: Mapped[str | None] = mapped_column(String(4))
    authorized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancellation_details: Mapped[dict | None] = mapped_column(JSONB)
    reconciled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("status IN ('authorized', 'captured', 'released', 'refunded')", name="ck_checkout_payment_status"),
        CheckConstraint("mode IN ('simulated', 'paypal_sandbox', 'dlocal_go_sandbox')", name="ck_checkout_payment_mode"),
        CheckConstraint("amount_minor > 0 AND captured_minor BETWEEN 0 AND amount_minor", name="ck_checkout_payment_amount"),
    )


class DLocalGoSandboxOrder(Base):
    __tablename__ = "dlocal_go_sandbox_orders"

    quote_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("checkout_quotes.id"), primary_key=True)
    order_id: Mapped[str] = mapped_column(String(80), unique=True)
    approval_url: Mapped[str] = mapped_column(String(512))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    release_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    release_fee_minor: Mapped[int | None] = mapped_column(BigInteger)
    merchant_reference: Mapped[str | None] = mapped_column(String(80))
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DLocalAbandonedOrder(Base):
    __tablename__ = "dlocal_abandoned_orders"

    order_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    quote_id: Mapped[UUID] = mapped_column(ForeignKey("checkout_quotes.id"))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    merchant_reference: Mapped[str | None] = mapped_column(String(80))
    reconcile_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DLocalSavedCard(Base):
    __tablename__ = "dlocal_saved_cards"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    customer_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    encrypted_token: Mapped[str] = mapped_column(String(768))
    token_digest: Mapped[str] = mapped_column(String(64), unique=True)
    brand: Mapped[str] = mapped_column(String(20))
    last4: Mapped[str] = mapped_column(String(4))
    holder_name: Mapped[str | None] = mapped_column(String(257))
    issuer: Mapped[str | None] = mapped_column(String(24))
    card_tier: Mapped[str | None] = mapped_column(String(12))
    expiry_month: Mapped[int]
    expiry_year: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DLocalCardSetup(Base):
    __tablename__ = "dlocal_card_setups"

    code_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    card_id: Mapped[UUID | None] = mapped_column(ForeignKey("dlocal_saved_cards.id"))


class DLocalSavedCardAttempt(Base):
    __tablename__ = "dlocal_saved_card_attempts"

    quote_id: Mapped[UUID] = mapped_column(ForeignKey("checkout_quotes.id"), primary_key=True)
    card_id: Mapped[UUID] = mapped_column(ForeignKey("dlocal_saved_cards.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    reconcile_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)


class ManualTestSettlement(Base):
    __tablename__ = "manual_test_settlements"

    checkout_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("checkout_payments.checkout_id"), primary_key=True)
    provider_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("providers.id"), index=True)
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    bank_reference: Mapped[str | None] = mapped_column(String(100), unique=True)

    @property
    def status(self) -> str:
        if self.paid_at:
            return "paid"
        return "approved" if self.approved_at else "pending"


class Settlement(Base):
    __tablename__ = "checkout_settlements"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    provider_id: Mapped[UUID] = mapped_column(ForeignKey("providers.id"), index=True)
    currency: Mapped[str] = mapped_column(String(3))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))

    __table_args__ = (CheckConstraint("amount_minor > 0", name="ck_checkout_settlement_amount"),)
