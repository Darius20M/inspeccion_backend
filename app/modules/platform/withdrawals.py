"""Money that evaluators and companies asked for, until somebody sends it from the bank."""
from datetime import timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import StringConstraints
from sqlalchemy import case, delete, func, select
from sqlalchemy.exc import IntegrityError

from app.api.dependencies import Database
from app.core.config import get_settings
from app.core.security import cipher, now
from app.modules.auth.repositories.authentication import audit
from app.modules.auth.schemas.authentication import Input, Reason
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import PlatformAdmin, auth_ip_budget
from app.modules.auth.services.otp import enqueue
from app.modules.notifications.services.push import company_push_users, enqueue_push
from app.modules.payments.models.withdrawal import Withdrawal, WithdrawalAllocation
from app.modules.platform.bookings import matches
from app.modules.platform.search import normalize
from app.modules.providers.models.provider import Provider
from app.modules.users.models.user import User

router = APIRouter(tags=["platform administration"], dependencies=[Depends(auth_ip_budget)])
NUMBER_KEY = "evaluator_document_encryption_key"
STATUS = case((Withdrawal.paid_at.is_not(None), "paid"), (Withdrawal.rejected_at.is_not(None), "rejected"), else_="pending")


class Paid(Input):
    reference: Annotated[str, StringConstraints(strip_whitespace=True, min_length=4, max_length=100)]


class Rejected(Input):
    reason: Reason


def withdrawal_status(row: Withdrawal) -> str:
    return "paid" if row.paid_at else "rejected" if row.rejected_at else "pending"


def withdrawal_view(row: Withdrawal, provider: Provider) -> dict:
    return {
        "id": row.id, "status": withdrawal_status(row), "person": provider.display_name,
        "evaluator_id": provider.evaluator_id, "company_id": provider.company_id, "currency": row.currency,
        "gross_minor": row.gross_minor, "fee_minor": row.fee_minor, "net_minor": row.gross_minor - row.fee_minor,
        "bank": row.bank, "last4": row.last4, "complete_account": row.encrypted_number is not None,
        "created_at": row.created_at, "paid_at": row.paid_at, "reference": row.reference,
        "rejected_at": row.rejected_at, "rejection_reason": row.rejection_reason,
    }


@router.get("/admin/control/withdrawals")
async def list_withdrawals(
    db: Database, identity: PlatformAdmin, status: Literal["pending", "paid", "rejected"] = "pending",
    q: Annotated[str, Query(max_length=120)] = "", offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
):
    query = select(Withdrawal, Provider).join(Provider, Provider.id == Withdrawal.provider_id)
    if words := normalize(q).split():
        query = query.where(matches(words, Provider.display_name, Withdrawal.bank, Withdrawal.reference, Withdrawal.last4))
    totals = query.with_only_columns(STATUS, Withdrawal.currency, func.count(),
                                     func.sum(Withdrawal.gross_minor - Withdrawal.fee_minor)).group_by(STATUS, Withdrawal.currency)
    groups = [{"status": state, "currency": currency, "count": count, "net_minor": int(net)}
              for state, currency, count, net in await db.execute(totals)]
    order = Withdrawal.created_at if status == "pending" else Withdrawal.created_at.desc()
    rows = await db.execute(query.where(STATUS == status).order_by(order, Withdrawal.id).offset(offset).limit(limit))
    return {"total": sum(group["count"] for group in groups if group["status"] == status), "totals": groups,
            "items": [withdrawal_view(row, provider) for row, provider in rows]}


async def locked(db: Database, withdrawal_id: UUID) -> tuple[Withdrawal, Provider]:
    provider_id = await db.scalar(select(Withdrawal.provider_id).where(Withdrawal.id == withdrawal_id))
    if provider_id is None:
        raise HTTPException(404, detail={"code": "WITHDRAWAL_NOT_FOUND"})
    # The same order as a new withdrawal, which reads the balance under this lock.
    provider = await db.get_one(Provider, provider_id, with_for_update=True)
    return await db.get_one(Withdrawal, withdrawal_id, with_for_update=True, populate_existing=True), provider


@router.post("/admin/control/withdrawals/{withdrawal_id}/account")
async def reveal_account(withdrawal_id: UUID, db: Database, identity: PlatformAdmin, response: Response):
    """The whole number, only for whoever makes the transfer. Every look stays in the record."""
    actor = await confirm_current_session(db, identity)
    row = await db.get(Withdrawal, withdrawal_id)
    if row is None:
        raise HTTPException(404, detail={"code": "WITHDRAWAL_NOT_FOUND"})
    if row.encrypted_number is None:
        raise HTTPException(409, detail={"code": "PAYOUT_ACCOUNT_INCOMPLETE"})
    audit(db, "payout_account_viewed", actor.id, withdrawal_id)
    response.headers["Cache-Control"] = "private, no-store"
    return {"bank": row.bank, "holder": row.holder, "account_type": row.account_type,
            "number": cipher(NUMBER_KEY).decrypt(row.encrypted_number.encode()).decode()}


async def notify(db: Database, row: Withdrawal, provider: Provider, outcome: str, message: str) -> None:
    if provider.company_id:
        people = await company_push_users(db, provider.company_id, "payout")
        await enqueue_push(db, people, f"company_payout_{outcome}", provider.company_id, event_id=row.id)
    else:
        people = {provider.evaluator_id}
        await enqueue_push(db, people, f"withdrawal_{outcome}", row.id)
    settings = get_settings()
    if settings.mail_encryption_key and settings.smtp_host and settings.smtp_from:
        for email in await db.scalars(select(User.email).where(User.id.in_(people), User.active.is_(True))):
            enqueue(db, email, "Tu retiro en CHEQUEAO", message, now() + timedelta(days=2))


@router.post("/admin/control/withdrawals/{withdrawal_id}/paid")
async def pay_withdrawal(withdrawal_id: UUID, data: Paid, db: Database, identity: PlatformAdmin):
    actor = await confirm_current_session(db, identity)
    row, provider = await locked(db, withdrawal_id)
    if row.reference == data.reference:
        return withdrawal_view(row, provider)
    if row.paid_at or row.rejected_at:
        raise HTTPException(409, detail={"code": "WITHDRAWAL_ALREADY_REVIEWED"})
    try:
        async with db.begin_nested():
            row.paid_at = now()
            row.reference = data.reference
            await db.flush()
    except IntegrityError as error:
        if getattr(error.orig, "sqlstate", None) != "23505":
            raise
        raise HTTPException(409, detail={"code": "SETTLEMENT_REFERENCE_CONFLICT"}) from None
    audit(db, "payout_withdrawal_paid", actor.id, withdrawal_id)
    await notify(db, row, provider, "paid", f"Enviamos tu retiro a tu cuenta de {row.bank} terminada en {row.last4}.\n\n"
                                            f"Referencia del banco: {row.reference}")
    return withdrawal_view(row, provider)


@router.post("/admin/control/withdrawals/{withdrawal_id}/reject")
async def reject_withdrawal(withdrawal_id: UUID, data: Rejected, db: Database, identity: PlatformAdmin):
    """The money goes back to the balance, as if it had never been asked for."""
    actor = await confirm_current_session(db, identity)
    row, provider = await locked(db, withdrawal_id)
    if row.rejected_at:
        return withdrawal_view(row, provider)
    if row.paid_at:
        raise HTTPException(409, detail={"code": "WITHDRAWAL_ALREADY_REVIEWED"})
    await db.execute(delete(WithdrawalAllocation).where(WithdrawalAllocation.withdrawal_id == withdrawal_id))
    row.rejected_at = now()
    row.rejection_reason = data.reason
    audit(db, "payout_withdrawal_rejected", actor.id, withdrawal_id)
    await notify(db, row, provider, "rejected", f"No pudimos enviar tu retiro y el dinero volvió a tu balance.\n\nMotivo: {data.reason}")
    return withdrawal_view(row, provider)
