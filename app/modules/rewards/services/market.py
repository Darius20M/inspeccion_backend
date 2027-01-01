"""Cuánto piden por vehículos parecidos y qué descontar por lo que hay que arreglar."""
from datetime import timedelta
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.bookings.models.booking import Booking
from app.modules.checkout.models.checkout import Checkout, CheckoutQuote
from app.modules.checkout.repositories.activity_vehicles import checkout_vehicle
from app.modules.inspections.models.inspection import Inspection
from app.modules.markets.models.market import Market
from app.modules.pricing.models.rate import Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.rewards.models.reward import VehicleListing
from app.modules.rewards.schemas.reward import MarketPrice, RepairPrice, VehicleMarket
from app.modules.vehicles.models.vehicle import VehicleModel
from app.modules.vehicles.services.catalog_photos import photo_url
from app.modules.workshops.models.workshop import Workshop, WorkshopQuote, WorkshopRequest
from app.modules.workshops.services.directory import pending_findings

# With fewer prices a single odd one would move the range.
ENOUGH = 5
RECENT = timedelta(days=365)


async def appraised(db: AsyncSession, inspection: Inspection):
    """The vehicle as it was chosen from the catalog when asking for the inspection."""
    return (await db.execute(
        select(VehicleModel.id, VehicleModel.photo_key, CheckoutQuote.details["vehicle_year"].as_integer().label("year"),
               CheckoutQuote.details["vehicle_description"].as_string().label("description"), Market.currency)
        .select_from(Booking).join(InspectionRequest, InspectionRequest.id == Booking.request_id).join(Quote, Quote.id == InspectionRequest.quote_id)
        .join(Market, Market.id == Quote.market_id).outerjoin(Checkout, Checkout.request_id == InspectionRequest.id)
        .outerjoin(CheckoutQuote, CheckoutQuote.id == Checkout.id).outerjoin(VehicleModel, checkout_vehicle())
        .where(Booking.id == inspection.booking_id))).one()


async def market_price(db: AsyncSession, model_id: UUID, year: int, currency: str, booking_id: UUID) -> MarketPrice | None:
    def point(part: float):
        return func.percentile_cont(part).within_group(VehicleListing.price_minor)

    low, usual, high, count = (await db.execute(select(point(0.1), point(0.5), point(0.9), func.count()).where(
        VehicleListing.vehicle_model_id == model_id, VehicleListing.year.between(year - 1, year + 1), VehicleListing.currency == currency,
        # What this customer is being asked says nothing about the others.
        or_(VehicleListing.booking_id.is_(None), VehicleListing.booking_id != booking_id),
        VehicleListing.observed_at > now() - RECENT))).one()
    if count < ENOUGH:
        return None
    return MarketPrice(low_minor=rounded(low), usual_minor=rounded(usual), high_minor=rounded(high), listings=count)


def rounded(value: float) -> int:
    """To the nearest thousand: the exact peso would promise more than these prices know."""
    return round(value / 100_000) * 100_000


async def repair_prices(db: AsyncSession, inspection: Inspection) -> list[RepairPrice]:
    """The lowest quote of a workshop for each finding that is still waiting."""
    quotes = (await db.execute(
        select(WorkshopQuote.lines, WorkshopQuote.total_minor, WorkshopRequest.findings, Workshop.name)
        .join(WorkshopRequest, WorkshopRequest.id == WorkshopQuote.request_id).join(Workshop, Workshop.id == WorkshopQuote.workshop_id)
        .where(WorkshopRequest.inspection_id == inspection.id, WorkshopRequest.status != "cancelled", WorkshopQuote.status == "quoted"))).all()
    best: dict[str, tuple[int, str]] = {}
    for lines, total, findings, workshop in quotes:
        for finding in findings:
            amount = total if len(findings) == 1 else sum(line["amount_minor"] for line in lines if line["label"].casefold() == finding["label"].casefold())
            if amount and (finding["key"] not in best or amount < best[finding["key"]][0]):
                best[finding["key"]] = (amount, workshop)
    return [RepairPrice(key=item.key, label=item.label, note=item.note, amount_minor=best.get(item.key, (None, None))[0],
                        workshop=best.get(item.key, (None, None))[1]) for item in await pending_findings(db, inspection)]


async def vehicle_market(db: AsyncSession, inspection: Inspection) -> VehicleMarket:
    vehicle = await appraised(db, inspection)
    asking = await db.scalar(select(VehicleListing.price_minor).where(VehicleListing.booking_id == inspection.booking_id))
    market = await market_price(db, vehicle.id, vehicle.year, vehicle.currency, inspection.booking_id) if vehicle.id and vehicle.year else None
    return VehicleMarket(vehicle_description=vehicle.description, vehicle_photo_url=photo_url(vehicle.photo_key), currency=vehicle.currency,
                         asking_minor=asking, market=market, repairs=await repair_prices(db, inspection))


async def save_asking(db: AsyncSession, inspection: Inspection, asking_minor: int) -> None:
    """Kept as one more price for that model, without anything that says whose it is when it is shown."""
    vehicle = await appraised(db, inspection)
    if vehicle.id is None or vehicle.year is None:
        return
    values = {"price_minor": asking_minor, "observed_at": now()}
    await db.execute(insert(VehicleListing).values(booking_id=inspection.booking_id, vehicle_model_id=vehicle.id, year=vehicle.year, currency=vehicle.currency,
                                                   **values).on_conflict_do_update(index_elements=[VehicleListing.booking_id], set_=values))
