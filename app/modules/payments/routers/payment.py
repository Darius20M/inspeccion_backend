from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Response
from starlette.concurrency import run_in_threadpool
from sqlalchemy import select

from app.api.dependencies import Database
from app.core.security import now
from app.integrations.payments.client import require_simulator
from app.modules.auth.repositories.authentication import audit, limit
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, PlatformAdmin, auth_ip_budget
from app.modules.checkout.models.checkout import CheckoutQuote
from app.modules.checkout.schemas.checkout import SimulationReconciliation
from app.modules.ledger.models.entry import PaymentEntry
from app.modules.payments.models.payment import Payment
from app.modules.payments.schemas.payment import AddTestCard, CustomerPaymentView
from app.modules.payments.services.balance import provider_available
from app.modules.payments.services.customer_payment import read_customer_payment
from app.modules.payments.services.payment import payment_for_admin, payment_view, refund, settle
from app.modules.payments.services.receipt import render_test_receipt
from app.modules.payments.services.test_cards import save_test_card, test_card_catalog
from app.modules.pricing.services.quote import require_customer
from app.modules.providers.services.provider import manage_provider

router = APIRouter(tags=["simulated payments"], dependencies=[Depends(auth_ip_budget)])
Currency = Annotated[str, Path(pattern=r"^[A-Z]{3}$")]


@router.get("/me/payment-methods/test-cards")
async def available_test_cards(db: Database, identity: CurrentUser):
    await require_customer(db, identity.user.id)
    return test_card_catalog()


@router.post("/me/payment-methods/test-cards")
async def add_test_card(data: AddTestCard, db: Database, identity: CurrentUser):
    await require_customer(db, identity.user.id)
    return await save_test_card(db, identity.user.id, data.id)


@router.get("/me/activity-checkouts/{checkout_id}/payment", response_model=CustomerPaymentView)
async def customer_payment(checkout_id: UUID, db: Database, identity: CurrentUser, response: Response):
    await require_customer(db, identity.user.id)
    response.headers["Cache-Control"] = "private, no-store"
    return await read_customer_payment(db, identity.user.id, checkout_id)


@router.get("/me/activity-checkouts/{checkout_id}/payment/receipt", response_class=Response,
            responses={200: {"content": {"application/pdf": {}}}})
async def customer_payment_receipt(
    checkout_id: UUID, db: Database, identity: CurrentUser, language: Literal["es", "en"] = "es",
):
    await require_customer(db, identity.user.id)
    payment = await read_customer_payment(db, identity.user.id, checkout_id)
    charge = payment.charge
    if not payment.receipt_available or charge is None:
        raise HTTPException(409, detail={"code": "PAYMENT_RECEIPT_UNAVAILABLE"})
    await limit(db, "payment_receipt", str(identity.user.id), 12, 60)
    contents = await run_in_threadpool(render_test_receipt, payment, charge, language)
    filename = "chequealo-test-payment" if language == "en" else "chequealo-pago-prueba"
    return Response(contents, media_type="application/pdf", headers={
        "Cache-Control": "private, no-store",
        "Content-Disposition": f'attachment; filename="{filename}-{payment.reference}.pdf"',
        "Content-Language": language,
        "X-Content-Type-Options": "nosniff",
    })


@router.get("/admin/simulated-payments/{checkout_id}")
async def payment_detail(checkout_id: UUID, db: Database, identity: PlatformAdmin):
    payment = await db.get(Payment, checkout_id)
    if payment is None or payment.mode != "simulated":
        raise HTTPException(404, detail={"code": "PAYMENT_NOT_FOUND"})
    quote = await db.get(CheckoutQuote, checkout_id)
    rows = (await db.scalars(select(PaymentEntry).where(
        PaymentEntry.checkout_id == checkout_id,
    ).order_by(PaymentEntry.created_at, PaymentEntry.kind))).all()
    return {
        **payment_view(payment), "price": quote.price, "provider_id": payment.provider_id,
        "entries": [{
            "kind": row.kind, "amount_minor": row.amount_minor, "processor_minor": row.processor_minor,
            "provider_minor": row.provider_minor, "platform_minor": row.platform_minor,
            "processing_minor": row.processing_minor, "tax_minor": row.tax_minor,
            "settlement_id": row.settlement_id, "created_at": row.created_at,
        } for row in rows],
    }


@router.post("/admin/simulated-payments/{checkout_id}/reconcile")
async def reconcile_payment(checkout_id: UUID, data: SimulationReconciliation, db: Database, identity: PlatformAdmin):
    require_simulator()
    actor = await confirm_current_session(db, identity)
    payment = await payment_for_admin(db, checkout_id)
    expected = payment.captured_minor if payment.status == "captured" else 0
    if payment.status == "authorized" or (payment.reference, expected, payment.currency) != (
        data.reference, data.captured_minor, data.currency,
    ):
        raise HTTPException(409, detail={"code": "SIMULATED_RECONCILIATION_MISMATCH"})
    if payment.reconciled_at is None:
        payment.reconciled_at = now()
        audit(db, "checkout_payment_reconciled", actor.id, checkout_id)
    return payment_view(payment)


@router.post("/admin/simulated-payments/{checkout_id}/refund")
async def refund_payment(checkout_id: UUID, db: Database, identity: PlatformAdmin):
    require_simulator()
    actor = await confirm_current_session(db, identity)
    payment = await payment_for_admin(db, checkout_id)
    if payment.status != "refunded":
        payment = await refund(db, checkout_id)
        audit(db, "checkout_payment_refunded", actor.id, checkout_id)
    return payment_view(payment)


@router.post("/admin/providers/{provider_id}/simulated-settlements/{currency}", status_code=201)
async def create_settlement(provider_id: UUID, currency: Currency, db: Database, identity: PlatformAdmin):
    require_simulator()
    actor = await confirm_current_session(db, identity)
    row = await settle(db, provider_id, currency, actor.id)
    audit(db, "checkout_provider_settled", actor.id, row.id)
    return {"id": row.id, "provider_id": row.provider_id, "currency": row.currency,
            "amount_minor": row.amount_minor, "created_at": row.created_at, "mode": "simulated"}


@router.get("/providers/{provider_id}/simulated-balance/{currency}")
async def provider_balance(provider_id: UUID, currency: Currency, db: Database, identity: CurrentUser):
    await manage_provider(db, provider_id, identity.user.id)
    outstanding = await provider_available(db, provider_id, currency)
    return {"provider_id": provider_id, "currency": currency, "pending_minor": outstanding, "mode": "simulated"}
