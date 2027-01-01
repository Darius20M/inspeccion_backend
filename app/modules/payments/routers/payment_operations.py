from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import StringConstraints
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.dependencies import Database
from app.core.config import get_settings
from app.core.security import now
from app.modules.auth.repositories.authentication import audit
from app.modules.auth.schemas.authentication import Input
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import PlatformAdmin, auth_ip_budget
from app.modules.checkout.models.checkout import CheckoutQuote
from app.modules.payments.models.payment import ManualTestSettlement
from app.modules.payments.services import routing
from app.modules.platform.settings import save_setting
from app.modules.providers.models.provider import Provider

router = APIRouter(tags=["payment operations"], dependencies=[Depends(auth_ip_budget)])


@router.get("/admin/payment-routing")
async def read_routing(db: Database, identity: PlatformAdmin):
    return {**(await routing.read_routing(db)).model_dump(), "configured": routing.configured_providers()}


@router.put("/admin/payment-routing")
async def update_routing(data: routing.PaymentRouting, db: Database, identity: PlatformAdmin):
    actor = await confirm_current_session(db, identity)
    configured = routing.configured_providers()
    if not configured[data.primary_card] or (data.primary_card == "dlocal_go_sandbox" and not data.dlocal_go_enabled):
        raise HTTPException(422, detail={"code": "PAYMENT_PRIMARY_UNAVAILABLE"})
    await save_setting(db, routing.KEY, data.model_dump())
    audit(db, "payment_routing_updated", actor.id)
    return {**data.model_dump(), "configured": configured}


class ConfirmTransfer(Input):
    reference: Annotated[str, StringConstraints(strip_whitespace=True, min_length=4, max_length=100)]


def settlement_view(row: ManualTestSettlement) -> dict:
    return {"checkout_id": row.checkout_id, "provider_id": row.provider_id, "amount_minor": row.amount_minor,
            "currency": row.currency, "created_at": row.created_at, "approved_at": row.approved_at, "paid_at": row.paid_at,
            "reference": row.bank_reference, "mode": "sandbox",
            "status": row.status}


def require_test_environment() -> None:
    if get_settings().app_env == "prod":
        raise HTTPException(404)


@router.get("/admin/test-payment-settlements")
async def list_settlements(
    db: Database, identity: PlatformAdmin, limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0, status: Literal["pending", "approved", "paid"] | None = None,
):
    require_test_environment()
    approved, paid = ManualTestSettlement.approved_at, ManualTestSettlement.paid_at
    states = {"pending": (approved.is_(None), paid.is_(None)), "approved": (approved.is_not(None), paid.is_(None)),
              "paid": (paid.is_not(None),)}
    query = (select(ManualTestSettlement, Provider.display_name, CheckoutQuote.details["vehicle_description"].as_string())
             .join(Provider, Provider.id == ManualTestSettlement.provider_id)
             .join(CheckoutQuote, CheckoutQuote.id == ManualTestSettlement.checkout_id)
             .where(*states.get(status, ()))
             .order_by(ManualTestSettlement.created_at.desc(), ManualTestSettlement.checkout_id)
             .offset(offset).limit(limit))
    return [{**settlement_view(row), "provider_name": name, "vehicle": vehicle}
            for row, name, vehicle in await db.execute(query)]


async def locked_settlement(db: Database, checkout_id: UUID) -> ManualTestSettlement:
    require_test_environment()
    row = await db.get(ManualTestSettlement, checkout_id, with_for_update=True)
    if row is None:
        raise HTTPException(404, detail={"code": "SETTLEMENT_NOT_FOUND"})
    return row


@router.post("/admin/test-payment-settlements/{checkout_id}/approve")
async def approve_settlement(checkout_id: UUID, db: Database, identity: PlatformAdmin):
    actor = await confirm_current_session(db, identity)
    row = await locked_settlement(db, checkout_id)
    if not row.approved_at:
        row.approved_at = now()
        audit(db, "test_payment_settlement_approved", actor.id, checkout_id)
    return settlement_view(row)


@router.post("/admin/test-payment-settlements/{checkout_id}/record-transfer")
async def record_transfer(checkout_id: UUID, data: ConfirmTransfer, db: Database, identity: PlatformAdmin):
    actor = await confirm_current_session(db, identity)
    row = await locked_settlement(db, checkout_id)
    if not row.approved_at:
        raise HTTPException(409, detail={"code": "SETTLEMENT_APPROVAL_REQUIRED"})
    if row.bank_reference == data.reference:
        return settlement_view(row)
    if row.paid_at or await db.scalar(select(ManualTestSettlement.checkout_id)
                                     .where(ManualTestSettlement.bank_reference == data.reference)):
        raise HTTPException(409, detail={"code": "SETTLEMENT_REFERENCE_CONFLICT"})
    try:
        async with db.begin_nested():
            row.bank_reference = data.reference
            row.paid_at = now()
            await db.flush()
    except IntegrityError as error:
        if getattr(error.orig, "sqlstate", None) != "23505":
            raise
        raise HTTPException(409, detail={"code": "SETTLEMENT_REFERENCE_CONFLICT"}) from None
    audit(db, "test_settlement_transfer_recorded", actor.id, checkout_id)
    return settlement_view(row)
