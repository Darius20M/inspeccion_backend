from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import Uuid, cast, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.checkout.models.checkout import Checkout, CheckoutOffer, CheckoutQuote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.vehicles.models.vehicle import VehicleModel
from app.modules.vehicles.services.catalog_photos import photo_url


def checkout_vehicle():
    return VehicleModel.id == cast(CheckoutQuote.details["vehicle_model_id"].as_string(), Uuid)


async def activity_vehicles(db: AsyncSession, quote_ids: Iterable[UUID]) -> dict[UUID, dict[str, UUID | str | None]]:
    ids = set(quote_ids)
    if not ids:
        return {}
    rows = await db.execute(select(
        CheckoutOffer.booking_quote_id, CheckoutOffer.checkout_id,
        CheckoutQuote.details["vehicle_description"].as_string(), VehicleModel.photo_key,
    ).join(CheckoutQuote, CheckoutQuote.id == CheckoutOffer.checkout_id)
      .outerjoin(VehicleModel, checkout_vehicle())
      .where(CheckoutOffer.booking_quote_id.in_(ids)))
    return {quote_id: {"checkout_id": checkout_id, "vehicle_description": description, "vehicle_photo_url": photo_url(key)}
            for quote_id, checkout_id, description, key in rows}


async def appointment_vehicles(db: AsyncSession, quote_ids: Iterable[UUID]) -> dict[UUID, dict[str, UUID | str | None]]:
    """The same for every appointment, also those that did not come from an offer."""
    ids = set(quote_ids)
    vehicles = await activity_vehicles(db, ids)
    missing = {quote_id for quote_id in ids if not vehicles.get(quote_id, {}).get("vehicle_description")}
    if missing:
        rows = await db.execute(select(
            InspectionRequest.quote_id, CheckoutQuote.id, CheckoutQuote.details["vehicle_description"].as_string(), VehicleModel.photo_key,
        ).join(Checkout, Checkout.request_id == InspectionRequest.id).join(CheckoutQuote, CheckoutQuote.id == Checkout.id)
          .outerjoin(VehicleModel, checkout_vehicle()).where(InspectionRequest.quote_id.in_(missing)))
        vehicles |= {quote_id: {"checkout_id": checkout_id, "vehicle_description": description, "vehicle_photo_url": photo_url(key)}
                     for quote_id, checkout_id, description, key in rows}
    return vehicles
