from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.ledger.models.entry import PaymentEntry
from app.modules.payments.models.payment import Payment
from app.modules.payments.models.withdrawal import Withdrawal, WithdrawalAllocation


def allocated_amount():
    return select(func.coalesce(func.sum(WithdrawalAllocation.gross_minor), 0)).where(
        WithdrawalAllocation.checkout_id == Payment.checkout_id,
    ).correlate(Payment).scalar_subquery()


async def provider_available(db: AsyncSession, provider_id: UUID, currency: str) -> int:
    entries = select(func.coalesce(func.sum(PaymentEntry.provider_minor), 0)).join(
        Payment, Payment.checkout_id == PaymentEntry.checkout_id,
    ).where(Payment.provider_id == provider_id, Payment.currency == currency).scalar_subquery()
    withdrawals = select(func.coalesce(func.sum(Withdrawal.gross_minor), 0)).where(
        Withdrawal.provider_id == provider_id, Withdrawal.currency == currency,
    ).scalar_subquery()
    return int(await db.scalar(select(entries - withdrawals)))
