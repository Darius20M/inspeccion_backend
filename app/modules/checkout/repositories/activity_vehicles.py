from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import Uuid, cast, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.checkout.models.checkout import CheckoutOffer, CheckoutQuote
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
