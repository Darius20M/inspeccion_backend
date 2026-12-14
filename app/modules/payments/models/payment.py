from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class CustomerTestCard(Base):
    __tablename__ = "customer_test_cards"

    customer_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    card_code: Mapped[str] = mapped_column(String(32), primary_key=True)


class Payment(Base):
    __tablename__ = "checkout_payments"

    checkout_id: Mapped[UUID] = mapped_column(ForeignKey("checkouts.id"), primary_key=True)
    status: Mapped[str] = mapped_column(String(16))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    captured_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    provider_id: Mapped[UUID | None] = mapped_column(ForeignKey("providers.id"), index=True)
    reference: Mapped[UUID] = mapped_column(default=uuid4, unique=True)
    method_brand: Mapped[str | None] = mapped_column(String(16))
    method_last4: Mapped[str | None] = mapped_column(String(4))
    authorized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reconciled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("status IN ('authorized', 'captured', 'released', 'refunded')", name="ck_checkout_payment_status"),
        CheckConstraint("amount_minor > 0 AND captured_minor BETWEEN 0 AND amount_minor", name="ck_checkout_payment_amount"),
    )


class Settlement(Base):
    __tablename__ = "checkout_settlements"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    provider_id: Mapped[UUID] = mapped_column(ForeignKey("providers.id"), index=True)
    currency: Mapped[str] = mapped_column(String(3))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))

    __table_args__ = (CheckConstraint("amount_minor > 0", name="ck_checkout_settlement_amount"),)
