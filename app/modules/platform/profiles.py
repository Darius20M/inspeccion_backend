"""Everything the administration knows about one evaluator or one company."""
from base64 import b64decode
from binascii import Error as Base64Error
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import StringConstraints
from sqlalchemy import func, select
from sqlalchemy.orm import undefer
from starlette.concurrency import run_in_threadpool

from app.api.dependencies import Database
from app.core.security import cipher, now
from app.modules.auth.repositories.authentication import audit
from app.modules.auth.schemas.authentication import Input
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import PlatformAdmin, auth_ip_budget
from app.modules.bookings.models.booking import Booking
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.checkout.models.checkout import DispatchProfile
from app.modules.checkout.services.reputation import MIN_BOOKINGS, MIN_RATINGS, provider_signals
from app.modules.companies.models.company import Company
from app.modules.companies.models.workspace import CompanyPayoutAccount
from app.modules.companies.services.public_page import company_images
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.inspections.models.rating import InspectionRating
from app.modules.markets.models.market import Market
from app.modules.memberships.models.membership import CompanyMembership
from app.modules.payments.models.withdrawal import PayoutAccount, Withdrawal
from app.modules.payments.services.balance import provider_available
from app.modules.platform.booking_actions import STATES
from app.modules.platform.bookings import count_bookings
from app.modules.platform.models import CompanyDocument
from app.modules.providers.models.provider import Provider
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.storage.services.profile_photo import sanitize_image
from app.modules.users.models.user import User

router = APIRouter(tags=["platform administration"], dependencies=[Depends(auth_ip_budget)])
KEY = "evaluator_document_encryption_key"
MAX_DOCUMENTS = 12
MAX_BYTES = 5_000_000


class DocumentInput(Input):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=80)]
    media_type: Literal["image", "application/pdf"]
    data: Annotated[str, StringConstraints(min_length=1, max_length=MAX_BYTES * 4 // 3 + 4)]


async def finances(db: Database, provider: Provider | None) -> dict | None:
    if provider is None:
        return None
    currency = await db.scalar(select(Market.currency).where(Market.id == provider.market_id))
    pending = await db.scalar(select(func.coalesce(func.sum(Withdrawal.gross_minor - Withdrawal.fee_minor), 0)).where(
        Withdrawal.provider_id == provider.id, Withdrawal.currency == currency,
        Withdrawal.paid_at.is_(None), Withdrawal.rejected_at.is_(None)))
    return {"currency": currency, "available_minor": await provider_available(db, provider.id, currency), "pending_minor": int(pending)}


async def tally(db: Database, scope) -> dict:
    return {key: await count_bookings(db, scope, value) for key, value in STATES.items()}


async def rating(db: Database, query) -> dict:
    count, average = (await db.execute(query)).one()
    return {"count": count, "average": float(average) if average is not None else None}


RATED = select(func.count(), func.avg(InspectionRating.stars))


@router.get("/admin/control/evaluators/{user_id}")
async def evaluator_sheet(user_id: UUID, db: Database, identity: PlatformAdmin):
    profile = await db.get(EvaluatorProfile, user_id)
    if profile is None:
        raise HTTPException(404, detail={"code": "EVALUATOR_NOT_FOUND"})
    provider = await db.scalar(select(Provider).where(Provider.evaluator_id == user_id))
    accounts = await db.scalars(select(PayoutAccount).where(PayoutAccount.evaluator_id == user_id).order_by(PayoutAccount.created_at))
    companies = await db.execute(select(Company.id, Company.brand_name).join(CompanyMembership, CompanyMembership.company_id == Company.id)
                                 .where(CompanyMembership.user_id == user_id, CompanyMembership.active.is_(True)))
    return {
        "provider_id": provider.id if provider else None, "capabilities": profile.capabilities,
        "score": await provider_score(db, provider), "finances": await finances(db, provider),
        "accounts": [{"id": row.id, "bank": row.bank, "holder": row.holder, "last4": row.last4,
                      "complete": row.encrypted_number is not None} for row in accounts],
        "companies": [{"id": company_id, "brand_name": name} for company_id, name in companies],
        "bookings": await tally(db, CalendarBlock.evaluator_id == user_id),
        "rating": await rating(db, RATED.where(InspectionRating.evaluator_id == user_id)),
    }


@router.get("/admin/control/companies/{company_id}")
async def company_sheet(company_id: UUID, db: Database, identity: PlatformAdmin):
    company = await db.get(Company, company_id)
    if company is None:
        raise HTTPException(404, detail={"code": "COMPANY_NOT_FOUND"})
    provider = await db.scalar(select(Provider).where(Provider.company_id == company_id))
    team = await db.execute(
        select(User.id, User.full_name, User.email, CompanyMembership.role, CompanyMembership.active, EvaluatorProfile.status)
        .join(CompanyMembership, CompanyMembership.user_id == User.id)
        .outerjoin(EvaluatorProfile, EvaluatorProfile.user_id == User.id)
        .where(CompanyMembership.company_id == company_id)
        .order_by(CompanyMembership.active.desc(), CompanyMembership.role.desc(), func.lower(User.full_name)))
    account = await db.get(CompanyPayoutAccount, company_id)
    documents = await db.scalars(select(CompanyDocument).where(CompanyDocument.company_id == company_id)
                                 .order_by(CompanyDocument.created_at, CompanyDocument.id))
    return {
        "id": company.id, "brand_name": company.brand_name, "legal_name": company.legal_name, "country_code": company.country_code,
        "status": company.status, "description": company.description, "provider_id": provider.id if provider else None,
        "images": await company_images(db, company_id), "finances": await finances(db, provider),
        "score": await provider_score(db, provider),
        "account": {"bank": account.bank, "holder": account.holder, "last4": account.last4,
                    "complete": account.encrypted_number is not None} if account else None,
        "team": [{"id": user_id, "full_name": name, "email": email, "role": role, "active": active, "evaluator_status": status}
                 for user_id, name, email, role, active, status in team],
        "bookings": await tally(db, InspectionRequest.company_id == company_id),
        "rating": await rating(db, RATED.join(Booking, Booking.id == InspectionRating.booking_id)
                               .join(InspectionRequest, InspectionRequest.id == Booking.request_id)
                               .where(InspectionRequest.company_id == company_id)),
        "documents": [document_view(row) for row in documents],
    }


async def provider_score(db: Database, provider: Provider | None) -> dict | None:
    """What the search knows: the offer is declared, the rest comes from the bookings."""
    if provider is None:
        return None
    row = await db.get(DispatchProfile, provider.id)
    return {"capabilities": row.signals["capabilities"] if row else [],
            "needed": {"ratings": MIN_RATINGS, "bookings": MIN_BOOKINGS}, **(await provider_signals(db, [provider.id]))[provider.id]}


def document_view(row: CompanyDocument) -> dict:
    return {"id": row.id, "name": row.name, "media_type": row.media_type, "created_at": row.created_at}


def clean_document(data: DocumentInput) -> tuple[str, bytes]:
    if data.media_type == "image":
        return "image/jpeg", sanitize_image(data.data, "COMPANY_DOCUMENT_INVALID", size=2000)
    try:
        content = b64decode(data.data, validate=True)
    except (Base64Error, ValueError):
        content = b""
    if not content.startswith(b"%PDF-") or len(content) > MAX_BYTES:
        raise HTTPException(422, detail={"code": "COMPANY_DOCUMENT_INVALID"})
    return data.media_type, content


@router.post("/admin/control/companies/{company_id}/documents", status_code=201)
async def add_document(company_id: UUID, data: DocumentInput, db: Database, identity: PlatformAdmin):
    actor = await confirm_current_session(db, identity)
    if await db.get(Company, company_id, with_for_update=True) is None:
        raise HTTPException(404, detail={"code": "COMPANY_NOT_FOUND"})
    if (await db.scalar(select(func.count()).where(CompanyDocument.company_id == company_id)) or 0) >= MAX_DOCUMENTS:
        raise HTTPException(409, detail={"code": "COMPANY_DOCUMENT_LIMIT"})
    media_type, content = await run_in_threadpool(clean_document, data)
    row = CompanyDocument(id=uuid4(), company_id=company_id, name=data.name, media_type=media_type,
                          encrypted_data=await run_in_threadpool(cipher(KEY).encrypt, content), created_at=now())
    db.add(row)
    audit(db, "company_document_added", actor.id, company_id)
    return document_view(row)


async def company_document(db: Database, company_id: UUID, document_id: UUID) -> CompanyDocument:
    row = await db.scalar(select(CompanyDocument).options(undefer(CompanyDocument.encrypted_data)).where(
        CompanyDocument.id == document_id, CompanyDocument.company_id == company_id))
    if row is None:
        raise HTTPException(404, detail={"code": "COMPANY_DOCUMENT_NOT_FOUND"})
    return row


@router.get("/admin/control/companies/{company_id}/documents/{document_id}")
async def read_document(company_id: UUID, document_id: UUID, db: Database, identity: PlatformAdmin):
    row = await company_document(db, company_id, document_id)
    content = await run_in_threadpool(cipher(KEY).decrypt, row.encrypted_data)
    audit(db, "company_document_viewed", identity.user.id, company_id)
    return Response(content, media_type=row.media_type, headers={"Cache-Control": "private, no-store", "Content-Disposition": "attachment"})


@router.delete("/admin/control/companies/{company_id}/documents/{document_id}", status_code=204)
async def remove_document(company_id: UUID, document_id: UUID, db: Database, identity: PlatformAdmin):
    actor = await confirm_current_session(db, identity)
    await db.delete(await company_document(db, company_id, document_id))
    audit(db, "company_document_removed", actor.id, company_id)
