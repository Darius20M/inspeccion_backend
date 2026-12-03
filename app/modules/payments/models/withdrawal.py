from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class PayoutAccount(Base):
    __tablename__ = "evaluator_payout_accounts"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    evaluator_id: Mapped[UUID] = mapped_column(ForeignKey("evaluator_profiles.user_id"), index=True)
    bank: Mapped[str] = mapped_column(String(80))
    holder: Mapped[str] = mapped_column(String(120))
    account_type: Mapped[str] = mapped_column(String(8))
    last4: Mapped[str] = mapped_column(String(4))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("account_type IN ('savings', 'checking') AND last4 ~ '^[0-9]{4}$'",
                        name="ck_evaluator_payout_account"),
    )


class Withdrawal(Base):
    __tablename__ = "evaluator_withdrawals"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    provider_id: Mapped[UUID] = mapped_column(ForeignKey("providers.id"))
    account_id: Mapped[UUID] = mapped_column()  # Keeps the idempotency fingerprint after account removal.
    bank: Mapped[str] = mapped_column(String(80))
    last4: Mapped[str] = mapped_column(String(4))
    currency: Mapped[str] = mapped_column(String(3))
    gross_minor: Mapped[int] = mapped_column(BigInteger)
    fee_minor: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("gross_minor > 0 AND fee_minor >= 0 AND fee_minor < gross_minor",
                        name="ck_evaluator_withdrawal_amounts"),
        Index("ix_evaluator_withdrawals_provider_currency", "provider_id", "currency"),
    )


class WithdrawalAllocation(Base):
    __tablename__ = "evaluator_withdrawal_allocations"

    withdrawal_id: Mapped[UUID] = mapped_column(ForeignKey("evaluator_withdrawals.id"), primary_key=True)
    checkout_id: Mapped[UUID] = mapped_column(ForeignKey("checkout_payments.checkout_id"), primary_key=True, index=True)
    gross_minor: Mapped[int] = mapped_column(BigInteger)
    fee_minor: Mapped[int] = mapped_column(BigInteger)

    __table_args__ = (
        CheckConstraint("gross_minor > 0 AND fee_minor >= 0 AND fee_minor <= gross_minor",
                        name="ck_evaluator_withdrawal_allocation"),
    )
