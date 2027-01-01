from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import String, cast, delete, exists, func, literal, select, tuple_, union_all
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Database
from app.core.config import get_settings
from app.core.security import cipher, now
from app.integrations.payments.client import require_simulator
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.bookings.models.booking import Booking
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.inspections.models.inspection import Inspection
from app.modules.ledger.models.entry import PaymentEntry
from app.modules.markets.models.market import Market
from app.modules.payments.models.payment import ManualTestSettlement, Payment
from app.modules.payments.models.withdrawal import PayoutAccount, Withdrawal, WithdrawalAllocation
from app.modules.payments.services.balance import allocated_amount, provider_available, tip_amount
from app.modules.platform.settings import payout_criteria
from app.modules.providers.models.provider import Provider
from app.modules.providers.services.provider import require_independent
from app.modules.requests.models.inspection_request import InspectionRequest

router = APIRouter(prefix="/evaluator/wallet", tags=["evaluator wallet"], dependencies=[Depends(auth_ip_budget)])
# Bank numbers use the key that already protects the identity documents.
NUMBER_KEY = "evaluator_document_encryption_key"
AccountNumber = Annotated[str, StringConstraints(pattern=r"^[0-9]{6,20}$")]


class BankAccountInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    bank: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=80)]
    holder: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=120)]
    account_type: Literal["savings", "checking"]
    last4: Annotated[str, StringConstraints(pattern=r"^[0-9]{4}$")]
    # Older apps only send the last four digits.
    number: AccountNumber | None = None

    @model_validator(mode="after")
    def same_account(self):
        if self.number and not self.number.endswith(self.last4):
            raise ValueError("The number must end in its last four digits")
        return self


class QuoteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_id: UUID
    amount_minor: Annotated[int, Field(strict=True, gt=0, le=10_000_000_000)]


class WithdrawalInput(QuoteInput):
    id: UUID
    expected_fee_minor: Annotated[int, Field(strict=True, ge=0, le=10_000_000_000)]


def fail(code: str, status: int = 409) -> HTTPException:
    return HTTPException(status, detail={"code": code})


async def provider_for(db: AsyncSession, user_id: UUID, *, lock: bool = False):
    query = select(Provider, Market.currency).join(Market).where(Provider.evaluator_id == user_id)
    if lock:
        query = query.with_for_update(of=Provider)
    row = (await db.execute(query)).one_or_none()
    return (row[0], row[1]) if row else (None, "DOP")


async def completed_count(db: AsyncSession, user_id: UUID) -> int:
    return int(await db.scalar(select(func.count(Inspection.id)).join(
        Booking, Booking.id == Inspection.booking_id,
    ).join(
        CalendarBlock, CalendarBlock.id == Booking.calendar_block_id,
    ).join(
        InspectionRequest, InspectionRequest.id == Booking.request_id,
    ).where(
        CalendarBlock.evaluator_id == user_id, Inspection.status == "submitted",
        InspectionRequest.status == "confirmed",
    )))


def account_view(account: PayoutAccount) -> dict:
    return {key: getattr(account, key) for key in ("id", "bank", "holder", "account_type", "last4")}


def withdrawal_amounts(currency: str, gross: int, fee: int) -> dict:
    return {"currency": currency, "gross_minor": gross, "fee_minor": fee, "net_minor": gross - fee}


def withdrawal_view(row: Withdrawal) -> dict:
    return {
        **withdrawal_amounts(row.currency, row.gross_minor, row.fee_minor),
        "id": row.id, "bank": row.bank, "last4": row.last4,
        "created_at": row.created_at.astimezone(UTC), "status": "simulated",
    }


async def payout_account(db: AsyncSession, user_id: UUID, account_id: UUID, *, lock: bool = False) -> PayoutAccount:
    query = select(PayoutAccount).where(PayoutAccount.id == account_id, PayoutAccount.evaluator_id == user_id)
    account = await db.scalar(query.with_for_update() if lock else query)
    if account is None:
        raise fail("PAYOUT_ACCOUNT_NOT_FOUND", 404)
    return account


@router.get("")
async def wallet(db: Database, identity: CurrentUser):
    user_id = identity.user.id
    await require_independent(db, user_id)
    provider, currency = await provider_for(db, user_id)
    criteria = await payout_criteria(db)
    total = 0
    available = 0
    test_settlements = []
    if provider:
        total = await db.scalar(select(func.coalesce(func.sum(PaymentEntry.provider_minor), 0)).join(
            Payment, Payment.checkout_id == PaymentEntry.checkout_id,
        ).where(
            Payment.provider_id == provider.id, Payment.currency == currency,
            PaymentEntry.kind.in_(("capture", "refund", "tip", "tip_refund")),
        ))
        available = await provider_available(db, provider.id, currency)
        if get_settings().app_env != "prod":
            rows = await db.scalars(select(ManualTestSettlement).where(
                ManualTestSettlement.provider_id == provider.id,
            ).order_by(ManualTestSettlement.created_at.desc(), ManualTestSettlement.checkout_id).limit(10))
            test_settlements = [{"checkout_id": row.checkout_id, "amount_minor": row.amount_minor,
                                 "currency": row.currency, "status": row.status, "created_at": row.created_at}
                                for row in rows]
    return {
        "currency": currency, "earned_minor": int(total), "available_minor": max(0, available),
        "completed_evaluations": await completed_count(db, user_id), "required_evaluations": criteria.required_evaluations,
        "fee_bps": criteria.evaluator_fee_bps,
        "simulation_enabled": get_settings().app_env != "prod" and get_settings().payment_simulation_enabled,
        "test_settlements": test_settlements,
    }


@router.get("/accounts")
async def accounts(db: Database, identity: CurrentUser):
    await require_independent(db, identity.user.id)
    rows = await db.scalars(select(PayoutAccount).where(PayoutAccount.evaluator_id == identity.user.id)
                            .order_by(PayoutAccount.created_at, PayoutAccount.id))
    return [account_view(row) for row in rows]


@router.put("/accounts")
async def save_account(data: BankAccountInput, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    await require_independent(db, actor.id)
    values = data.model_dump(exclude={"number"})
    await db.execute(insert(PayoutAccount).values(
        **values, evaluator_id=actor.id, created_at=now(),
        encrypted_number=cipher(NUMBER_KEY).encrypt(data.number.encode()).decode() if data.number else None,
    ).on_conflict_do_nothing(index_elements=[PayoutAccount.id]))
    result = account_view(await payout_account(db, actor.id, data.id))
    if result != values:
        raise fail("PAYOUT_ACCOUNT_CONFLICT")
    return result


@router.delete("/accounts/{account_id}", status_code=204)
async def remove_account(account_id: UUID, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    await require_independent(db, actor.id)
    await db.execute(delete(PayoutAccount).where(PayoutAccount.id == account_id, PayoutAccount.evaluator_id == actor.id))


async def withdrawal_plan(db: AsyncSession, user_id: UUID, provider: Provider | None, currency: str,
                          amount: int, *, lock: bool = False) -> list[tuple[UUID, int, int]]:
    criteria = await payout_criteria(db)
    if await completed_count(db, user_id) < criteria.required_evaluations:
        raise fail("WITHDRAWAL_EVALUATIONS_REQUIRED")
    if not provider:
        raise fail("WITHDRAWAL_INSUFFICIENT_BALANCE")
    if currency == "DOP" and amount < criteria.minimum_dop_minor:
        raise fail("PAYOUT_MINIMUM_NOT_REACHED")
    used, tip = allocated_amount(), tip_amount()
    settled = exists(select(PaymentEntry.checkout_id).where(
        PaymentEntry.checkout_id == Payment.checkout_id, PaymentEntry.kind == "settlement",
    )).correlate(Payment)
    query = select(Payment.checkout_id, PaymentEntry.provider_minor + tip, used, tip).join(
        PaymentEntry, (PaymentEntry.checkout_id == Payment.checkout_id) & (PaymentEntry.kind == "capture"),
    ).where(
        Payment.provider_id == provider.id, Payment.currency == currency, Payment.status == "captured",
        PaymentEntry.provider_minor + tip > used, ~settled,
    ).order_by(PaymentEntry.created_at, Payment.checkout_id)
    if criteria.reconciliation_age_days:
        query = query.where(Payment.reconciled_at <= now() - timedelta(days=criteria.reconciliation_age_days))
    credits = (await db.execute(query.with_for_update(of=Payment) if lock else query)).all()
    if amount > await provider_available(db, provider.id, currency):
        raise fail("WITHDRAWAL_INSUFFICIENT_BALANCE")
    allocations = []
    remaining = amount
    for checkout_id, credit, previous, tipped in credits:
        previous, tipped = int(previous), int(tipped)
        portion = min(remaining, credit - previous)
        # Cumulative rounding charges the same fee whether one inspection is withdrawn in one part or many.
        # The tip goes out first and pays nothing.
        allocations.append((checkout_id, portion, criteria.fee(max(0, previous + portion - tipped)) - criteria.fee(max(0, previous - tipped))))
        remaining -= portion
        if not remaining:
            break
    if remaining:
        raise fail("WITHDRAWAL_INSUFFICIENT_BALANCE")
    if sum(fee for _, _, fee in allocations) >= amount:
        raise fail("WITHDRAWAL_AMOUNT_TOO_SMALL")
    return allocations


@router.post("/withdrawals/quote")
async def quote_withdrawal(data: QuoteInput, db: Database, identity: CurrentUser):
    require_simulator()
    user_id = identity.user.id
    await require_independent(db, user_id)
    await payout_account(db, user_id, data.account_id)
    provider, currency = await provider_for(db, user_id)
    plan = await withdrawal_plan(db, user_id, provider, currency, data.amount_minor)
    return withdrawal_amounts(currency, data.amount_minor, sum(fee for _, _, fee in plan))


@router.post("/withdrawals")
async def withdraw(data: WithdrawalInput, db: Database, identity: CurrentUser):
    require_simulator()
    actor = await confirm_current_session(db, identity)
    await require_independent(db, actor.id)
    provider, currency = await provider_for(db, actor.id, lock=True)
    prior = await db.get(Withdrawal, data.id)
    if prior is not None:
        if not provider or (prior.provider_id, prior.account_id, prior.gross_minor, prior.fee_minor) != (
            provider.id, data.account_id, data.amount_minor, data.expected_fee_minor,
        ):
            raise fail("WITHDRAWAL_REQUEST_CONFLICT")
        return withdrawal_view(prior)
    account = await payout_account(db, actor.id, data.account_id, lock=True)
    plan = await withdrawal_plan(db, actor.id, provider, currency, data.amount_minor, lock=True)
    assert provider is not None
    fee = sum(value for _, _, value in plan)
    if data.expected_fee_minor != fee:
        raise fail("WITHDRAWAL_QUOTE_CHANGED")
    row = Withdrawal(id=data.id, provider_id=provider.id, account_id=account.id, bank=account.bank,
                     last4=account.last4, currency=currency, gross_minor=data.amount_minor, fee_minor=fee, created_at=now())
    inserted = await db.scalar(insert(Withdrawal).values(
        id=row.id, provider_id=row.provider_id, account_id=row.account_id, bank=row.bank, last4=row.last4,
        currency=row.currency, gross_minor=row.gross_minor, fee_minor=row.fee_minor, created_at=row.created_at,
        holder=account.holder, account_type=account.account_type, encrypted_number=account.encrypted_number,
    ).on_conflict_do_nothing(index_elements=[Withdrawal.id]).returning(Withdrawal.id))
    if inserted is None:
        raise fail("WITHDRAWAL_REQUEST_CONFLICT")
    db.add_all(WithdrawalAllocation(withdrawal_id=row.id, checkout_id=checkout, gross_minor=gross, fee_minor=fee)
               for checkout, gross, fee in plan)
    return withdrawal_view(row)


@router.get("/transactions")
async def transactions(
    db: Database, identity: CurrentUser, before_at: datetime | None = None,
    before_id: Annotated[str | None, Query(max_length=65)] = None, limit: Annotated[int, Query(ge=1, le=50)] = 25,
):
    await require_independent(db, identity.user.id)
    if (before_at is None) != (before_id is None) or (before_at is not None and before_at.utcoffset() is None):
        raise fail("INVALID_WALLET_CURSOR", 422)
    provider, currency = await provider_for(db, identity.user.id)
    if not provider:
        return {"items": [], "next_cursor": None}
    ledger = select(
        (cast(PaymentEntry.checkout_id, String) + literal(":") + PaymentEntry.kind).label("id"),
        PaymentEntry.kind.label("kind"), PaymentEntry.provider_minor.label("amount_minor"),
        literal(None, type_=String).label("bank"), literal(None, type_=String).label("last4"),
        literal(0).label("fee_minor"), PaymentEntry.created_at.label("created_at"),
    ).join(Payment, Payment.checkout_id == PaymentEntry.checkout_id).where(
        Payment.provider_id == provider.id, Payment.currency == currency, PaymentEntry.provider_minor != 0,
    )
    withdrawn = select(cast(Withdrawal.id, String), literal("withdrawal"), -Withdrawal.gross_minor,
                       Withdrawal.bank, Withdrawal.last4, Withdrawal.fee_minor, Withdrawal.created_at).where(
        Withdrawal.provider_id == provider.id, Withdrawal.currency == currency, Withdrawal.rejected_at.is_(None),
    )
    entries = union_all(ledger, withdrawn).subquery()
    query = select(entries).order_by(entries.c.created_at.desc(), entries.c.id.desc()).limit(limit + 1)
    if before_at is not None:
        query = query.where(tuple_(entries.c.created_at, entries.c.id) < tuple_(before_at.astimezone(UTC), before_id))
    rows = (await db.execute(query)).mappings().all()
    page = rows[:limit]
    return {"items": [dict(item) for item in page], "next_cursor": {
        "at": page[-1]["created_at"], "id": page[-1]["id"],
    } if len(rows) > limit else None}
