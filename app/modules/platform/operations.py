from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, or_, select

from app.api.dependencies import Database
from app.core.config import get_settings
from app.modules.auth.services.authorization import PlatformAdmin, auth_ip_budget, staff_areas
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.support_case import BookingSupportCase
from app.modules.catalog.models.service_type import ServiceType, VehicleClass
from app.modules.checkout.models.checkout import CheckoutPolicy
from app.modules.companies.models.company import Company
from app.modules.customers.models.customer import HelpCase, Invoice
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.markets.models.market import Market
from app.modules.payments.models.payment import ManualTestSettlement
from app.modules.payments.models.withdrawal import Withdrawal
from app.modules.platform.bookings import (
    CASE_AUTHOR, CHARGE_PENDING, PROVIDER_PENDING, VEHICLE, booking_rows, count_bookings, joined, joined_cases,
)
from app.modules.platform.search import search
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.users.models.user import User
from app.modules.workshops.models.workshop import WorkshopQuote, WorkshopRequest

router = APIRouter(tags=["platform administration"], dependencies=[Depends(auth_ip_budget)])
RECENT_FIRST = (InspectionRequest.cancelled_at.desc(), InspectionRequest.id)


@router.get("/admin/control/search")
async def search_everything(db: Database, identity: PlatformAdmin, q: Annotated[str, Query(max_length=120)] = ""):
    return await search(db, q, areas=await staff_areas(db, identity.user.id))


@router.get("/admin/control/cancellations")
async def pending_cancellations(
    db: Database, identity: PlatformAdmin, by: Literal["customer", "provider"] = "customer",
    limit: Annotated[int, Query(ge=1, le=100)] = 30, offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
):
    pending = CHARGE_PENDING if by == "customer" else PROVIDER_PENDING
    return {"total": await count_bookings(db, pending),
            "items": await booking_rows(db, pending, order=RECENT_FIRST, offset=offset, limit=limit)}


@router.get("/admin/control/bookings/{reference}")
async def admin_booking(reference: UUID, db: Database, identity: PlatformAdmin):
    """Open a booking, or the request behind it when nobody was assigned."""
    rows = await booking_rows(db, or_(Booking.id == reference, InspectionRequest.id == reference), limit=1)
    if not rows:
        raise HTTPException(404, detail={"code": "BOOKING_NOT_FOUND"})
    return rows[0]


@router.get("/admin/control/inbox")
async def inbox(db: Database, identity: PlatformAdmin, limit: Annotated[int, Query(ge=1, le=20)] = 5):
    """What is waiting for this administrator, newest first within each kind. Other areas look empty."""
    areas = await staff_areas(db, identity.user.id)

    def can(area: str) -> bool:
        return areas is None or area in areas

    counts = dict.fromkeys(("identity", "companies", "support", "charges", "provider_cancellations", "settlements", "withdrawals",
                            "workshops", "help_cases", "invoices"), 0)
    items: dict[str, list] = {"identity": [], "companies": [], "support": [], "charges": [], "settlements": []}
    oldest = []
    if can("people"):
        waiting = (EvaluatorProfile.status == "pending", EvaluatorProfile.verification_submitted_at.is_not(None))
        people = await db.execute(
            select(User.id, User.full_name, EvaluatorProfile.verification_submitted_at)
            .join(EvaluatorProfile, EvaluatorProfile.user_id == User.id).where(*waiting)
            .order_by(EvaluatorProfile.verification_submitted_at.desc()).limit(limit)
        )
        items["identity"] = [{"id": id, "full_name": name, "at": at} for id, name, at in people]
        counts["identity"], first = (await db.execute(
            select(func.count(), func.min(EvaluatorProfile.verification_submitted_at)).where(*waiting))).one()
        oldest.append(first)
    if can("companies"):
        companies = await db.scalars(select(Company).where(Company.status == "pending")
                                     .order_by(func.lower(Company.brand_name), Company.id).limit(limit))
        items["companies"] = [{"id": row.id, "brand_name": row.brand_name} for row in companies]
        counts["companies"] = await db.scalar(select(func.count()).select_from(Company).where(Company.status == "pending"))
    if can("support"):
        unanswered = BookingSupportCase.resolved_at.is_(None)
        cases = await db.execute(joined_cases(CASE_AUTHOR, VEHICLE).where(unanswered)
                                 .order_by(BookingSupportCase.created_at.desc(), BookingSupportCase.id).limit(limit))
        items["support"] = [{"id": case.id, "category": case.category, "description": case.description, "author_name": name,
                             "vehicle": vehicle, "at": case.created_at} for case, name, vehicle in cases]
        counts["support"], first = (await db.execute(
            select(func.count(), func.min(BookingSupportCase.created_at)).where(unanswered))).one()
        oldest.append(first)
        counts["help_cases"], first = (await db.execute(
            select(func.count(), func.min(HelpCase.created_at)).where(HelpCase.resolved_at.is_(None)))).one()
        oldest.append(first)
    if can("payments"):
        pending = (Withdrawal.paid_at.is_(None), Withdrawal.rejected_at.is_(None))
        counts["withdrawals"], first = (await db.execute(select(func.count(), func.min(Withdrawal.created_at)).where(*pending))).one()
        oldest += [first, await db.scalar(joined(func.min(InspectionRequest.cancelled_at)).where(CHARGE_PENDING))]
        counts["invoices"], first = (await db.execute(
            select(func.count(), func.min(Invoice.requested_at)).where(Invoice.issued_at.is_(None)))).one()
        oldest.append(first)
        counts["charges"] = await count_bookings(db, CHARGE_PENDING)
        counts["provider_cancellations"] = await count_bookings(db, PROVIDER_PENDING)
        items["charges"] = await booking_rows(db, CHARGE_PENDING, order=RECENT_FIRST, limit=limit)
        if get_settings().app_env != "prod":
            settlements = (await db.execute(
                select(ManualTestSettlement.currency, func.count(), func.sum(ManualTestSettlement.amount_minor),
                       func.min(ManualTestSettlement.created_at))
                .where(ManualTestSettlement.approved_at.is_(None), ManualTestSettlement.paid_at.is_(None))
                .group_by(ManualTestSettlement.currency).order_by(ManualTestSettlement.currency)
            )).all()
            items["settlements"] = [{"currency": currency, "count": count, "amount_minor": int(amount), "at": at}
                                    for currency, count, amount, at in settlements]
            counts["settlements"] = sum(row[1] for row in settlements)
            oldest += [row[3] for row in settlements]
    if can("workshops"):
        counts["workshops"], first = (await db.execute(
            select(func.count(), func.min(WorkshopRequest.created_at)).select_from(WorkshopQuote)
            .join(WorkshopRequest, WorkshopRequest.id == WorkshopQuote.request_id)
            .where(WorkshopQuote.status.in_(("sent", "seen")), WorkshopRequest.status == "open"))).one()
        oldest.append(first)
    return {"counts": counts, "oldest": min((at for at in oldest if at), default=None), **items}


@router.get("/admin/checkout-policies")
async def list_policies(db: Database, identity: PlatformAdmin):
    """The latest version for each combination, so the panel can offer names instead of identifiers."""
    keys = (CheckoutPolicy.market_id, CheckoutPolicy.service_type_id, CheckoutPolicy.vehicle_class_id, CheckoutPolicy.modality)
    rows = await db.execute(
        select(CheckoutPolicy, Market.name, Market.currency, ServiceType.name, VehicleClass.name)
        .join(Market, Market.id == CheckoutPolicy.market_id)
        .join(ServiceType, ServiceType.id == CheckoutPolicy.service_type_id)
        .join(VehicleClass, VehicleClass.id == CheckoutPolicy.vehicle_class_id)
        .distinct(*keys).order_by(*keys, CheckoutPolicy.version.desc())
    )
    return sorted(({
        "market_id": row.market_id, "service_id": row.service_type_id, "vehicle_id": row.vehicle_class_id,
        "modality": row.modality, "version": row.version, "market": market, "currency": currency, "service": service,
        "vehicle": vehicle,
    } for row, market, currency, service, vehicle in rows),
        key=lambda item: (item["market"], item["service"], item["vehicle"], item["modality"]))
