from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.bookings.models.booking import Booking
from app.modules.checkout.models.checkout import Checkout, CheckoutQuote
from app.modules.checkout.repositories.activity_vehicles import appointment_vehicles
from app.modules.checkout.services.fulfillment import schedule_retry
from app.modules.customers.models.customer import CustomerFavorite
from app.modules.customers.schemas.customer import FavoriteView, PastVisit, ProviderHistory, RepeatVisit
from app.modules.inspections.models.inspection import Inspection
from app.modules.pricing.models.rate import ProviderRate, Quote
from app.modules.providers.services.directory import provider_cards
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.workshops.models.workshop import Workshop, WorkshopImage, WorkshopQuote, WorkshopRequest
from app.modules.workshops.services.directory import image_url

MAX_FAVORITES = 100
VISITS = 5


def visits(customer_id: UUID, *entities):
    return (select(*entities).select_from(Booking).join(InspectionRequest, InspectionRequest.id == Booking.request_id)
            .join(Quote, Quote.id == InspectionRequest.quote_id).join(ProviderRate, ProviderRate.id == Quote.rate_id)
            .outerjoin(Inspection, Inspection.booking_id == Booking.id).where(Quote.customer_id == customer_id))


async def favorites(db: AsyncSession, customer_id: UUID) -> list[FavoriteView]:
    rows = list(await db.scalars(select(CustomerFavorite).where(CustomerFavorite.user_id == customer_id)
                                 .order_by(CustomerFavorite.created_at.desc(), CustomerFavorite.id)))
    cards = {card.id: card for card in await provider_cards(db, [row.provider_id for row in rows if row.provider_id])}
    served = {provider_id: (times, last) for provider_id, times, last in await db.execute(
        visits(customer_id, ProviderRate.provider_id, func.count(), func.max(Inspection.submitted_at))
        .where(ProviderRate.provider_id.in_(cards), Inspection.status == "submitted").group_by(ProviderRate.provider_id))}
    shops = {shop.id: shop for shop in await db.scalars(select(Workshop).where(
        Workshop.id.in_([row.workshop_id for row in rows if row.workshop_id]), Workshop.active.is_(True)))}
    work = {shop: values for shop, *values in await db.execute(
        select(WorkshopQuote.workshop_id, func.avg(WorkshopRequest.stars), func.count(WorkshopRequest.stars),
               func.count().filter(WorkshopRequest.customer_id == customer_id, WorkshopRequest.status == "done"),
               func.max(WorkshopRequest.finished_at).filter(WorkshopRequest.customer_id == customer_id))
        .join(WorkshopRequest, WorkshopRequest.quote_id == WorkshopQuote.id)
        .where(WorkshopQuote.workshop_id.in_(shops)).group_by(WorkshopQuote.workshop_id))}
    logos = dict((await db.execute(select(WorkshopImage.workshop_id, WorkshopImage.id).where(
        WorkshopImage.workshop_id.in_(shops), WorkshopImage.kind == "logo"))).tuples().all())
    report = await db.scalar(visits(customer_id, Booking.id).where(Inspection.status == "submitted")
                             .order_by(Inspection.submitted_at.desc()).limit(1)) if shops else None
    result = []
    for row in rows:
        if card := cards.get(row.provider_id):
            times, last = served.get(card.id, (0, None))
            result.append(FavoriteView(
                id=card.id, kind="company" if card.kind == "company" else "evaluator", name=card.display_name, photo=card.photo,
                rating=card.rating, rating_count=card.rating_count, modalities=card.modalities, base_minor=card.base_minor,
                currency=card.currency, times=times, last_at=last))
        elif shop := shops.get(row.workshop_id):
            stars, count, times, last = work.get(shop.id, (None, 0, 0, None))
            result.append(FavoriteView(
                id=shop.id, kind="workshop", name=shop.name, logo=image_url(logos[shop.id]) if shop.id in logos else None,
                rating=round(float(stars), 1) if stars is not None else None, rating_count=count, services=shop.services,
                warranty_months=shop.warranty_months, times=times, last_at=last, report_booking_id=report))
    return result


async def add(db: AsyncSession, customer_id: UUID, *, provider_id: UUID | None = None, workshop_id: UUID | None = None) -> None:
    exists = (await provider_cards(db, [provider_id]) if provider_id
              else await db.scalar(select(Workshop.id).where(Workshop.id == workshop_id, Workshop.active.is_(True))))
    if not exists:
        raise HTTPException(404, detail={"code": "PROVIDER_NOT_FOUND" if provider_id else "WORKSHOP_NOT_FOUND"})
    if (await db.scalar(select(func.count()).where(CustomerFavorite.user_id == customer_id)) or 0) >= MAX_FAVORITES:
        raise HTTPException(409, detail={"code": "FAVORITES_FULL"})
    await db.execute(insert(CustomerFavorite).values(user_id=customer_id, provider_id=provider_id, workshop_id=workshop_id, created_at=now())
                     .on_conflict_do_nothing())


async def remove(db: AsyncSession, customer_id: UUID, target) -> None:
    await db.execute(delete(CustomerFavorite).where(CustomerFavorite.user_id == customer_id, target))


async def provider_history(db: AsyncSession, customer_id: UUID, provider_id: UUID) -> ProviderHistory:
    rows = (await db.execute(
        visits(customer_id, Booking.id, Quote.id.label("quote_id"), Quote.center_id, Quote.starts_at, ProviderRate.modality,
               Inspection.status.label("inspection"), Checkout, CheckoutQuote)
        .outerjoin(Checkout, Checkout.request_id == InspectionRequest.id).outerjoin(CheckoutQuote, CheckoutQuote.id == Checkout.id)
        .where(ProviderRate.provider_id == provider_id, InspectionRequest.status == "confirmed")
        .order_by(Quote.starts_at.desc(), Booking.id).limit(VISITS))).all()
    vehicles = await appointment_vehicles(db, [row.quote_id for row in rows])
    repeat = None
    for row in rows:
        place = row.CheckoutQuote and row.CheckoutQuote.details.get("location")
        if place and (details := await schedule_retry(db, row.CheckoutQuote)):
            repeat = RepeatVisit(details=details, modality=row.modality, location=place, center_id=row.center_id,
                                 address=row.Checkout.meeting_address or row.CheckoutQuote.details.get("meeting_address"))
            break
    saved = await db.scalar(select(CustomerFavorite.id).where(
        CustomerFavorite.user_id == customer_id, CustomerFavorite.provider_id == provider_id))
    return ProviderHistory(favorite=saved is not None, repeat=repeat, visits=[
        PastVisit(booking_id=row.id, vehicle=vehicles.get(row.quote_id, {}).get("vehicle_description"), starts_at=row.starts_at,
                  report=row.inspection == "submitted") for row in rows])
