"""Every conversation of a customer: with evaluators, with companies and with workshops."""
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.journey import BookingMessage
from app.modules.checkout.repositories.activity_vehicles import appointment_vehicles
from app.modules.checkout.repositories.customer_confirmation import awaiting_customer_confirmation
from app.modules.companies.models.company import Company
from app.modules.customers.schemas.customer import CustomerConversation
from app.modules.inspections.models.inspection import Inspection
from app.modules.pricing.models.rate import Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.workshops.models.workshop import Workshop, WorkshopImage, WorkshopMessage, WorkshopQuote, WorkshopRequest
from app.modules.workshops.services.directory import image_url

SHOWN = 60


async def conversations(db: AsyncSession, customer_id: UUID) -> list[CustomerConversation]:
    items = [*await with_evaluators(db, customer_id), *await with_workshops(db, customer_id)]
    return sorted(items, key=lambda item: item.last_at, reverse=True)


async def with_evaluators(db: AsyncSession, customer_id: UUID) -> list[CustomerConversation]:
    """Those with messages and the open appointments, where the customer may want to write first."""
    last = select(BookingMessage).where(BookingMessage.booking_id == Booking.id).order_by(
        BookingMessage.created_at.desc(), BookingMessage.id.desc()).limit(1).correlate(Booking).lateral()
    unread = select(func.count(BookingMessage.id)).where(
        BookingMessage.booking_id == Booking.id, BookingMessage.sender_id != customer_id, BookingMessage.read_at.is_(None),
    ).correlate(Booking).scalar_subquery()
    open_visit = (InspectionRequest.status == "confirmed") & func.coalesce(Inspection.status != "submitted", True)
    at = func.coalesce(last.c.created_at, Booking.confirmed_at)
    rows = (await db.execute(
        select(Booking.id, Booking.evaluator_name, Company.brand_name.label("company"), Quote.id.label("quote_id"), Quote.starts_at,
               open_visit.label("open"), last.c.body, last.c.sender_id, at.label("at"), unread.label("unread"))
        .select_from(Booking).join(InspectionRequest, InspectionRequest.id == Booking.request_id).join(Quote, Quote.id == InspectionRequest.quote_id)
        .outerjoin(Company, Company.id == InspectionRequest.company_id).outerjoin(Inspection, Inspection.booking_id == Booking.id).outerjoin(last, last.c.booking_id == Booking.id)
        .where(Quote.customer_id == customer_id, last.c.id.is_not(None) | open_visit, ~awaiting_customer_confirmation(InspectionRequest.id))
        .order_by(at.desc(), Booking.id).limit(SHOWN))).all()
    vehicles = await appointment_vehicles(db, [row.quote_id for row in rows])
    return [CustomerConversation(
        id=row.id, kind="company" if row.company else "evaluator", name=row.evaluator_name, company=row.company,
        subject=vehicles.get(row.quote_id, {}).get("vehicle_description"),
        vehicle_photo_url=vehicles.get(row.quote_id, {}).get("vehicle_photo_url"), starts_at=row.starts_at, open=row.open,
        last_body=row.body, last_mine=row.sender_id == customer_id, last_at=row.at, unread=row.unread) for row in rows]


async def with_workshops(db: AsyncSession, customer_id: UUID) -> list[CustomerConversation]:
    last = select(WorkshopMessage).where(WorkshopMessage.quote_id == WorkshopQuote.id).order_by(
        WorkshopMessage.created_at.desc(), WorkshopMessage.id.desc()).limit(1).correlate(WorkshopQuote).lateral()
    unread = select(func.count(WorkshopMessage.id)).where(
        WorkshopMessage.quote_id == WorkshopQuote.id, WorkshopMessage.from_customer.is_(False),
        WorkshopMessage.created_at > func.coalesce(WorkshopQuote.customer_read_at, func.to_timestamp(0)),
    ).correlate(WorkshopQuote).scalar_subquery()
    logo = select(WorkshopImage.id).where(WorkshopImage.workshop_id == Workshop.id, WorkshopImage.kind == "logo").limit(1).correlate(Workshop).scalar_subquery()
    rows = (await db.execute(
        select(WorkshopQuote.id, WorkshopRequest, Workshop.id.label("workshop_id"), Workshop.name, logo.label("logo"),
               last.c.body, last.c.from_customer, last.c.created_at, unread.label("unread"))
        .select_from(WorkshopQuote).join(WorkshopRequest, WorkshopRequest.id == WorkshopQuote.request_id)
        .join(Workshop, Workshop.id == WorkshopQuote.workshop_id).join(last, last.c.quote_id == WorkshopQuote.id)
        .where(WorkshopRequest.customer_id == customer_id).order_by(last.c.created_at.desc()).limit(SHOWN))).all()
    return [CustomerConversation(
        id=row.id, kind="workshop", name=row.name, logo=image_url(row.logo) if row.logo else None, workshop_id=row.workshop_id,
        request_id=row.WorkshopRequest.id, subject=", ".join(item["label"] for item in row.WorkshopRequest.findings) or None,
        # The same rule that decides whether a message can still be written.
        open=row.WorkshopRequest.status == "open" or (row.WorkshopRequest.status != "cancelled" and row.WorkshopRequest.quote_id == row.id),
        last_body=row.body, last_mine=row.from_customer, last_at=row.created_at, unread=row.unread) for row in rows]
