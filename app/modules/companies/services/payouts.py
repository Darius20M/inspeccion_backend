"""Saldo de la empresa, su cuenta bancaria y los retiros."""
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import String, cast, exists, func, literal, null, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import cipher, now
from app.integrations.payments.client import require_simulator
from app.modules.auth.repositories.authentication import audit
from app.modules.bookings.models.booking import Booking
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.checkout.models.checkout import Checkout, CheckoutQuote
from app.modules.companies.models.workspace import CompanyPayoutAccount
from app.modules.companies.schemas.workspace import (
    BalanceMovement, CompanyBalance, PayoutAccountSave, PayoutAccountView, WithdrawalInput, WithdrawalView,
)
from app.modules.companies.services.company import company_access
from app.modules.ledger.models.entry import PaymentEntry
from app.modules.payments.models.payment import Payment
from app.modules.payments.models.withdrawal import Withdrawal, WithdrawalAllocation
from app.modules.payments.services.balance import allocated_amount, provider_available, tip_amount
from app.modules.platform.settings import payout_criteria
from app.modules.providers.models.provider import Provider
from app.modules.requests.repositories.company_payments import provider_market
from app.modules.users.models.user import User

NUMBER_KEY = "evaluator_document_encryption_key"
MOVEMENTS_PAGE = 20


def account_view(row: CompanyPayoutAccount | None) -> PayoutAccountView | None:
    return PayoutAccountView(id=row.id, bank=row.bank, holder=row.holder, account_type=row.account_type, last4=row.last4) if row else None


def withdrawal_view(row: Withdrawal) -> WithdrawalView:
    return WithdrawalView(id=row.id, currency=row.currency, gross_minor=row.gross_minor, fee_minor=row.fee_minor,
                          net_minor=row.gross_minor - row.fee_minor, last4=row.last4, created_at=row.created_at)


async def withdrawable(db: AsyncSession, provider_id: UUID, currency: str, age_days: int, *, lock: bool = False):
    """What is left of each charge whose review period is over, the oldest first."""
    used, tip = allocated_amount(), tip_amount()
    settled = exists(select(PaymentEntry.checkout_id).where(
        PaymentEntry.checkout_id == Payment.checkout_id, PaymentEntry.kind == "settlement")).correlate(Payment)
    query = select(Payment.checkout_id, PaymentEntry.provider_minor + tip, used, tip).join(
        PaymentEntry, (PaymentEntry.checkout_id == Payment.checkout_id) & PaymentEntry.kind.in_(("capture", "cancellation_fee")),
    ).where(Payment.provider_id == provider_id, Payment.currency == currency, Payment.status == "captured",
            PaymentEntry.provider_minor + tip > used, ~settled).order_by(PaymentEntry.created_at, Payment.checkout_id)
    if age_days:
        query = query.where(Payment.reconciled_at <= now() - timedelta(days=age_days))
    rows = await db.execute(query.with_for_update(of=Payment) if lock else query)
    return [(checkout_id, int(credit), int(previous), int(tipped)) for checkout_id, credit, previous, tipped in rows]


async def balances(db: AsyncSession, provider_id: UUID, currency: str, age_days: int) -> tuple[int, int]:
    total = max(0, await provider_available(db, provider_id, currency))
    ready = sum(credit - used for _, credit, used, _ in await withdrawable(db, provider_id, currency, age_days))
    available = min(ready, total)
    return available, total - available


async def movements(db: AsyncSession, provider_id: UUID, currency: str, age_days: int, before: datetime | None):
    evaluator = select(User.full_name).join(CalendarBlock, CalendarBlock.evaluator_id == User.id).join(
        Booking, Booking.calendar_block_id == CalendarBlock.id).where(Booking.request_id == Checkout.request_id).correlate(Checkout).scalar_subquery()
    pending = Payment.reconciled_at.is_(None) | (Payment.reconciled_at > now() - timedelta(days=age_days)) if age_days else literal(False)
    ledger = select(
        (cast(PaymentEntry.checkout_id, String) + literal(":") + PaymentEntry.kind).label("id"), PaymentEntry.kind.label("kind"),
        PaymentEntry.provider_minor.label("amount_minor"), PaymentEntry.created_at.label("at"),
        CheckoutQuote.details["vehicle_description"].as_string().label("vehicle"), evaluator.label("evaluator"),
        cast(null(), String).label("last4"), (pending & (Payment.status == "captured")).label("in_review"),
    ).join(Payment, Payment.checkout_id == PaymentEntry.checkout_id).join(Checkout, Checkout.id == Payment.checkout_id).join(
        CheckoutQuote, CheckoutQuote.id == Checkout.id,
    ).where(Payment.provider_id == provider_id, Payment.currency == currency, PaymentEntry.provider_minor != 0)
    withdrawn = select(cast(Withdrawal.id, String), literal("withdrawal"), -Withdrawal.gross_minor, Withdrawal.created_at,
                       cast(null(), String), cast(null(), String), Withdrawal.last4, literal(False)).where(
        Withdrawal.provider_id == provider_id, Withdrawal.currency == currency, Withdrawal.rejected_at.is_(None))
    entries = union_all(ledger, withdrawn).subquery()
    query = select(entries).order_by(entries.c.at.desc(), entries.c.id.desc()).limit(MOVEMENTS_PAGE + 1)
    if before is not None:
        query = query.where(entries.c.at < before)
    rows = (await db.execute(query)).all()
    kinds = {"capture": "evaluation", "cancellation_fee": "cancellation", "refund": "refund", "settlement": "withdrawal", "withdrawal": "withdrawal", "tip": "tip", "tip_refund": "refund"}
    page = [BalanceMovement(id=row.id, kind=kinds.get(row.kind, "evaluation"), amount_minor=row.amount_minor, at=row.at,
                            vehicle_description=row.vehicle if row.kind != "settlement" else None, evaluator_name=row.evaluator, last4=row.last4,
                            in_review=bool(row.in_review) and row.amount_minor > 0) for row in rows[:MOVEMENTS_PAGE]]
    return page, page[-1].at if len(rows) > MOVEMENTS_PAGE else None


async def company_balance(db: AsyncSession, company_id: UUID, before: datetime | None) -> CompanyBalance:
    provider_id, timezone, currency = await provider_market(db, company_id)
    criteria = await payout_criteria(db)
    available, review, page, cursor = 0, 0, [], None
    if provider_id is not None:
        available, review = await balances(db, provider_id, currency, criteria.reconciliation_age_days)
        page, cursor = await movements(db, provider_id, currency, criteria.reconciliation_age_days, before)
    settings = get_settings()
    return CompanyBalance(
        currency=currency, timezone=timezone, available_minor=available, in_review_minor=review, fee_bps=criteria.company_fee_bps,
        minimum_minor=criteria.minimum_dop_minor if currency == "DOP" else 0,
        withdrawals_enabled=settings.app_env != "prod" and settings.payment_simulation_enabled,
        account=account_view(await db.get(CompanyPayoutAccount, company_id)), movements=page, next_before=cursor,
    )


async def save_account(db: AsyncSession, company_id: UUID, actor_id: UUID, data: PayoutAccountSave) -> PayoutAccountView:
    values = data.model_dump(exclude={"number"})
    number = cipher(NUMBER_KEY).encrypt(data.number.encode()).decode() if data.number else None
    await company_access(db, company_id, actor_id, permission="owner", lock=True)
    row = await db.get(CompanyPayoutAccount, company_id, with_for_update=True)
    if row is None:
        row = CompanyPayoutAccount(company_id=company_id, id=uuid4(), updated_at=now(), encrypted_number=number, **values)
        db.add(row)
    elif number or any(getattr(row, key) != value for key, value in values.items()):
        for key, value in values.items():
            setattr(row, key, value)
        row.encrypted_number = number
        # A different account gets a different id, so a withdrawal prepared for the old one is refused.
        row.id, row.updated_at = uuid4(), now()
    await db.flush()
    audit(db, "company_payout_account_updated", actor_id, company_id)
    return account_view(row)


async def withdraw(db: AsyncSession, company_id: UUID, actor_id: UUID, data: WithdrawalInput) -> WithdrawalView:
    def refuse(code: str) -> HTTPException:
        return HTTPException(409, detail={"code": code})

    require_simulator()
    await company_access(db, company_id, actor_id, permission="owner", lock=True)
    provider = await db.scalar(select(Provider).where(Provider.company_id == company_id).with_for_update())
    if provider is None:
        raise refuse("WITHDRAWAL_INSUFFICIENT_BALANCE")
    _, _, currency = await provider_market(db, company_id)
    prior = await db.get(Withdrawal, data.id)
    if prior is not None:
        if (prior.provider_id, prior.account_id, prior.gross_minor, prior.fee_minor) != (
                provider.id, data.account_id, data.amount_minor, data.expected_fee_minor):
            raise refuse("WITHDRAWAL_REQUEST_CONFLICT")
        return withdrawal_view(prior)
    account = await db.get(CompanyPayoutAccount, company_id, with_for_update=True)
    if account is None or account.id != data.account_id:
        raise HTTPException(404, detail={"code": "PAYOUT_ACCOUNT_NOT_FOUND"})
    criteria = await payout_criteria(db)
    if currency == "DOP" and data.amount_minor < criteria.minimum_dop_minor:
        raise refuse("PAYOUT_MINIMUM_NOT_REACHED")
    credits = await withdrawable(db, provider.id, currency, criteria.reconciliation_age_days, lock=True)
    if data.amount_minor > min(sum(credit - used for _, credit, used, _ in credits), await provider_available(db, provider.id, currency)):
        raise refuse("WITHDRAWAL_INSUFFICIENT_BALANCE")
    remaining, parts = data.amount_minor, []
    for checkout_id, credit, used, tipped in credits:
        portion = min(remaining, credit - used)
        # The tip goes out first and pays no fee.
        parts.append((checkout_id, portion, criteria.fee(max(0, used + portion - tipped), company=True) - criteria.fee(max(0, used - tipped), company=True)))
        remaining -= portion
        if not remaining:
            break
    fee = sum(part[2] for part in parts)
    if fee != data.expected_fee_minor:
        raise refuse("WITHDRAWAL_QUOTE_CHANGED")
    row = Withdrawal(id=data.id, provider_id=provider.id, account_id=account.id, bank=account.bank, last4=account.last4,
                     currency=currency, gross_minor=data.amount_minor, fee_minor=fee, created_at=now(), holder=account.holder,
                     account_type=account.account_type, encrypted_number=account.encrypted_number)
    db.add(row)
    await db.flush()
    db.add_all(WithdrawalAllocation(withdrawal_id=row.id, checkout_id=checkout_id, gross_minor=gross, fee_minor=part_fee)
               for checkout_id, gross, part_fee in parts)
    audit(db, "company_withdrawal_requested", actor_id, row.id)
    return withdrawal_view(row)


async def withdrawals_between(db: AsyncSession, provider_id: UUID, currency: str, start: datetime, end: datetime) -> list[Withdrawal]:
    return list(await db.scalars(select(Withdrawal).where(
        Withdrawal.provider_id == provider_id, Withdrawal.currency == currency, Withdrawal.created_at >= start, Withdrawal.created_at < end,
        Withdrawal.rejected_at.is_(None),
    ).order_by(Withdrawal.created_at)))


async def count_withdrawals(db: AsyncSession, provider_id: UUID, currency: str, start: datetime, end: datetime) -> int:
    return int(await db.scalar(select(func.count(Withdrawal.id)).where(
        Withdrawal.provider_id == provider_id, Withdrawal.currency == currency, Withdrawal.created_at >= start, Withdrawal.created_at < end,
        Withdrawal.rejected_at.is_(None))))
