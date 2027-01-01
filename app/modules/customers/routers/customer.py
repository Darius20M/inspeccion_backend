from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response

from app.api.dependencies import Database
from app.modules.auth.repositories.authentication import limit as rate_limit
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, PlatformAdmin, auth_ip_budget
from app.modules.bookings.routers.support_case import require_owned_booking
from app.modules.bookings.schemas.support_case import SupportResponse
from app.modules.customers.models.customer import CustomerFavorite
from app.modules.customers.schemas.customer import (
    AdminHelpCasePage, AdminInvoicePage, AlertChoices, CustomerConversation, FavoriteView, HelpCaseInput, HelpCaseView,
    InvoiceContext, InvoiceInput, InvoiceView, IssueInvoice, ProviderHistory, TaxDetails, TaxProfileView,
)
from app.modules.customers.services import alerts, conversations, favorites, help, invoices
from app.modules.pricing.services.quote import require_customer

router = APIRouter(tags=["customer space"], dependencies=[Depends(auth_ip_budget)])
Page = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=100_000)]
INVOICE = "/me/activity-checkouts/{checkout_id}/invoice"


async def reader(db: Database, identity: CurrentUser) -> UUID:
    await require_customer(db, identity.user.id)
    return identity.user.id


async def writer(db: Database, identity: CurrentUser) -> UUID:
    actor = await confirm_current_session(db, identity)
    await require_customer(db, actor.id)
    return actor.id


async def admin(db: Database, identity: PlatformAdmin) -> UUID:
    return (await confirm_current_session(db, identity)).id


Reader = Annotated[UUID, Depends(reader)]
Writer = Annotated[UUID, Depends(writer)]
Admin = Annotated[UUID, Depends(admin)]


@router.get("/me/conversations", response_model=list[CustomerConversation])
async def own_conversations(db: Database, customer: Reader):
    return await conversations.conversations(db, customer)


@router.get("/me/alert-choices", response_model=AlertChoices)
async def read_alert_choices(db: Database, customer: Reader):
    return await alerts.read_choices(db, customer)


@router.put("/me/alert-choices", response_model=AlertChoices)
async def save_alert_choices(data: AlertChoices, db: Database, customer: Writer):
    return await alerts.save_choices(db, customer, data)


@router.get("/me/help-cases", response_model=list[HelpCaseView])
async def own_help_cases(db: Database, customer: Reader):
    return await help.own_cases(db, customer)


@router.post("/me/help-cases", status_code=201, response_model=HelpCaseView)
async def open_help_case(data: HelpCaseInput, db: Database, customer: Writer):
    await rate_limit(db, "help_case", str(customer), 10, 3600)
    if data.booking_id:
        await require_owned_booking(db, data.booking_id, customer)
    return await help.open_case(db, customer, data)


@router.get("/me/favorites", response_model=list[FavoriteView])
async def own_favorites(db: Database, customer: Reader):
    return await favorites.favorites(db, customer)


@router.put("/me/favorites/providers/{provider_id}", status_code=204)
async def add_provider(provider_id: UUID, db: Database, customer: Writer):
    await favorites.add(db, customer, provider_id=provider_id)


@router.delete("/me/favorites/providers/{provider_id}", status_code=204)
async def remove_provider(provider_id: UUID, db: Database, customer: Writer):
    await favorites.remove(db, customer, CustomerFavorite.provider_id == provider_id)


@router.put("/me/favorites/workshops/{workshop_id}", status_code=204)
async def add_workshop(workshop_id: UUID, db: Database, customer: Writer):
    await favorites.add(db, customer, workshop_id=workshop_id)


@router.delete("/me/favorites/workshops/{workshop_id}", status_code=204)
async def remove_workshop(workshop_id: UUID, db: Database, customer: Writer):
    await favorites.remove(db, customer, CustomerFavorite.workshop_id == workshop_id)


@router.get("/me/providers/{provider_id}/history", response_model=ProviderHistory)
async def provider_history(provider_id: UUID, db: Database, customer: Reader):
    return await favorites.provider_history(db, customer, provider_id)


@router.get("/me/tax-profile", response_model=TaxProfileView | None)
async def read_tax_profile(db: Database, customer: Reader):
    return await invoices.read_profile(db, customer)


@router.put("/me/tax-profile", response_model=TaxProfileView)
async def save_tax_profile(data: TaxDetails, db: Database, customer: Writer):
    return await invoices.save_profile(db, customer, data)


@router.get(INVOICE, response_model=InvoiceContext)
async def read_invoice(checkout_id: UUID, db: Database, customer: Reader):
    return await invoices.context(db, customer, checkout_id)


@router.post(INVOICE, status_code=201, response_model=InvoiceView)
async def ask_for_invoice(checkout_id: UUID, data: InvoiceInput, db: Database, customer: Writer):
    return await invoices.request_invoice(db, customer, checkout_id, data)


@router.get(INVOICE + "/pdf", response_class=Response, responses={200: {"content": {"application/pdf": {}}}})
async def download_invoice(checkout_id: UUID, db: Database, customer: Reader):
    row = await invoices.invoice_pdf(db, customer, checkout_id)
    return Response(row.pdf, media_type="application/pdf", headers={
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
        "Content-Disposition": f'attachment; filename="chequeao-factura-{row.number}.pdf"'})


@router.get("/admin/help-cases", response_model=AdminHelpCasePage)
async def admin_help_cases(db: Database, _: PlatformAdmin, status: Literal["open", "resolved"] | None = None, offset: Offset = 0, limit: Page = 20):
    items, total = await help.admin_cases(db, status, offset, limit)
    return {"items": items, "total": total}


@router.get("/admin/help-cases/{case_id}/photos")
async def admin_help_photos(case_id: UUID, db: Database, _: PlatformAdmin) -> list[str]:
    return await help.admin_photos(db, case_id)


@router.put("/admin/help-cases/{case_id}/response", response_model=HelpCaseView)
async def answer_help_case(case_id: UUID, data: SupportResponse, db: Database, actor: Admin):
    return await help.answer(db, case_id, actor, data.response)


@router.get("/admin/invoices", response_model=AdminInvoicePage)
async def admin_invoices(db: Database, _: PlatformAdmin, status: Literal["requested", "issued"] | None = None, offset: Offset = 0, limit: Page = 20):
    items, total = await invoices.admin_invoices(db, status, offset, limit)
    return {"items": items, "total": total}


@router.put("/admin/invoices/{checkout_id}", response_model=InvoiceView)
async def issue_invoice(checkout_id: UUID, data: IssueInvoice, db: Database, actor: Admin):
    return await invoices.issue(db, checkout_id, actor, data)
