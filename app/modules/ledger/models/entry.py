from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class PaymentEntry(Base):
    __tablename__ = "checkout_payment_entries"

    checkout_id: Mapped[UUID] = mapped_column(ForeignKey("checkout_payments.checkout_id"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), primary_key=True)
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    processor_minor: Mapped[int] = mapped_column(BigInteger)
    provider_minor: Mapped[int] = mapped_column(BigInteger)
    platform_minor: Mapped[int] = mapped_column(BigInteger)
    processing_minor: Mapped[int] = mapped_column(BigInteger)
    tax_minor: Mapped[int] = mapped_column(BigInteger)
    settlement_id: Mapped[UUID | None] = mapped_column(ForeignKey("checkout_settlements.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("amount_minor >= 0 AND processor_minor = provider_minor + platform_minor "
                        "+ processing_minor + tax_minor", name="ck_checkout_entry_balanced"),
    )
