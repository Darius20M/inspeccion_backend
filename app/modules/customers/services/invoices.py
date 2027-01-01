"""The customer asks for an invoice and the platform uploads the one it issued. Nothing here invents a fiscal number."""
from base64 import b64decode
from binascii import Error as Base64Error
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.core.security import now
from app.modules.auth.repositories.authentication import audit
from app.modules.catalog.models.service_type import ServiceType
from app.modules.checkout.models.checkout import CheckoutQuote
from app.modules.customers.models.customer import CustomerTaxProfile, Invoice
from app.modules.customers.schemas.customer import (
    AdminInvoiceView, InvoiceContext, InvoiceInput, InvoiceView, IssueInvoice, TaxDetails, TaxProfileView,
)
from app.modules.notifications.services.push import enqueue_push
from app.modules.payments.services.customer_payment import read_customer_payment
from app.modules.rewards.services.pricing import final_price
from app.modules.users.models.user import User


def invoice_view(row: Invoice) -> InvoiceView:
    return InvoiceView(status="issued" if row.number else "requested", **{key: getattr(row, key) for key in InvoiceView.model_fields if key != "status"})


async def read_profile(db: AsyncSession, customer_id: UUID) -> TaxProfileView | None:
    row = await db.get(CustomerTaxProfile, customer_id)
    return TaxProfileView.model_validate(row, from_attributes=True) if row else None


async def save_profile(db: AsyncSession, customer_id: UUID, data: TaxDetails) -> TaxProfileView:
    details = {key: getattr(data, key) for key in TaxProfileView.model_fields}
    await db.execute(insert(CustomerTaxProfile).values(user_id=customer_id, updated_at=now(), **details).on_conflict_do_update(
        index_elements=[CustomerTaxProfile.user_id], set_={**details, "updated_at": now()}))
    return TaxProfileView(**details)


async def context(db: AsyncSession, customer_id: UUID, checkout_id: UUID) -> InvoiceContext:
    payment = await read_customer_payment(db, customer_id, checkout_id)
    quote = await db.get_one(CheckoutQuote, checkout_id)
    service = await db.get(ServiceType, UUID(quote.details["service_type_id"]))
    amount = payment.charge.amount_minor if payment.charge else payment.amount_minor
    # The tax belongs to the full price; a cancellation charge is invoiced as one amount.
    full = amount == final_price(quote)["total_minor"]
    invoice = await db.get(Invoice, checkout_id)
    return InvoiceContext(
        available=payment.status == "captured" and payment.charge is not None,
        service=service.name if service else "Evaluación", vehicle=quote.details.get("vehicle_description"),
        served_at=payment.charge.created_at if payment.charge else quote.starts_at, timezone=payment.timezone, amount_minor=amount,
        tax_minor=quote.price.get("tax_minor", 0) if full else 0, currency=payment.currency,
        invoice=invoice_view(invoice) if invoice else None, profile=await read_profile(db, customer_id))


async def request_invoice(db: AsyncSession, customer_id: UUID, checkout_id: UUID, data: InvoiceInput) -> InvoiceView:
    about = await context(db, customer_id, checkout_id)
    if not about.available:
        raise HTTPException(409, detail={"code": "INVOICE_UNAVAILABLE"})
    details = {key: getattr(data, key) for key in TaxProfileView.model_fields}
    row = await db.get(Invoice, checkout_id, with_for_update=True)
    if row and row.number:
        raise HTTPException(409, detail={"code": "INVOICE_ISSUED"})
    if row is None:
        values = {**details, "customer_id": customer_id, "amount_minor": about.amount_minor, "tax_minor": about.tax_minor,
                  "currency": about.currency, "requested_at": now()}
        # Two taps ask once.
        await db.execute(insert(Invoice).values(checkout_id=checkout_id, **values).on_conflict_do_nothing())
        row = await db.get_one(Invoice, checkout_id)
        audit(db, "invoice_requested", customer_id, checkout_id)
    else:
        for key, value in details.items():
            setattr(row, key, value)
    if data.save:
        await save_profile(db, customer_id, data)
    return invoice_view(row)


async def invoice_pdf(db: AsyncSession, customer_id: UUID, checkout_id: UUID) -> Invoice:
    row = await db.scalar(select(Invoice).options(undefer(Invoice.pdf)).where(
        Invoice.checkout_id == checkout_id, Invoice.customer_id == customer_id, Invoice.number.is_not(None)))
    if row is None:
        raise HTTPException(404, detail={"code": "INVOICE_NOT_FOUND"})
    return row


async def admin_invoices(db: AsyncSession, status: str | None, offset: int, limit: int) -> tuple[list[AdminInvoiceView], int]:
    query = select(Invoice, User.full_name).join(User, User.id == Invoice.customer_id)
    if status:
        query = query.where(Invoice.number.is_(None) if status == "requested" else Invoice.number.is_not(None))
    total = await db.scalar(query.with_only_columns(func.count())) or 0
    rows = (await db.execute(query.order_by(Invoice.requested_at.desc(), Invoice.checkout_id).offset(offset).limit(limit))).tuples()
    return [AdminInvoiceView(**invoice_view(row).model_dump(), customer_id=row.customer_id, customer_name=name) for row, name in rows], total


async def issue(db: AsyncSession, checkout_id: UUID, actor_id: UUID, data: IssueInvoice) -> InvoiceView:
    try:
        contents = b64decode(data.pdf, validate=True)
    except (Base64Error, ValueError):
        contents = b""
    if not contents.startswith(b"%PDF-"):
        raise HTTPException(422, detail={"code": "INVOICE_PDF_INVALID"})
    row = await db.get(Invoice, checkout_id, with_for_update=True)
    if row is None:
        raise HTTPException(404, detail={"code": "INVOICE_NOT_FOUND"})
    if row.number:
        raise HTTPException(409, detail={"code": "INVOICE_ISSUED"})
    if await db.scalar(select(Invoice.checkout_id).where(Invoice.number == data.number)):
        raise HTTPException(409, detail={"code": "INVOICE_NUMBER_USED"})
    row.number, row.issued_at, row.pdf = data.number, now(), contents
    audit(db, "invoice_issued", actor_id, checkout_id)
    await enqueue_push(db, {row.customer_id}, "invoice_ready", checkout_id)
    return invoice_view(row)
