"""Datos del evaluador, del vehículo y de la llegada que comparten la tarjeta, el enlace público y la preparación."""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from hmac import compare_digest
from math import ceil
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import fingerprint
from app.integrations.maps.client import driving_route
from app.modules.bookings.services.journey import Journey
from app.modules.catalog.models.service_type import VehicleClass
from app.modules.checkout.models.checkout import Checkout, CheckoutQuote
from app.modules.checkout.repositories.activity_vehicles import checkout_vehicle
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.inspections.models.rating import InspectionRating
from app.modules.inspections.twin import model_key
from app.modules.vehicles.models.vehicle import VehicleModel
from app.modules.vehicles.services.catalog_photos import photo_url

# Without a newer position the phone drops the estimate by itself, even offline.
ESTIMATE_TTL = timedelta(minutes=5)
VIN = re.compile(r"\b[A-HJ-NPR-Z0-9]{17}\b", re.IGNORECASE)


def short_name(name: str) -> str:
    first, *rest = name.split() or [""]
    return f"{first} {rest[0][0]}." if rest else first


@dataclass
class EvaluatorCard:
    photo: str | None
    rating: float | None


def photo_signature(evaluator_id: UUID, photo: str) -> str:
    return fingerprint(f"evaluator-photo:{evaluator_id}:{sha256(photo.encode()).hexdigest()}")[:24]


async def evaluator_card(db: AsyncSession, evaluator_id: UUID) -> EvaluatorCard:
    profile = await db.get(EvaluatorProfile, evaluator_id)
    photo = (profile.personal_details or {}).get("photo") if profile else None
    rating = await db.scalar(select(func.avg(InspectionRating.stars)).where(InspectionRating.evaluator_id == evaluator_id))
    return EvaluatorCard(photo=f"/evaluator-photos/{evaluator_id.hex}-{photo_signature(evaluator_id, photo)}" if photo else None,
                         rating=round(float(rating), 1) if rating is not None else None)


async def evaluator_photo(db: AsyncSession, key: str) -> str | None:
    """Foto en base64 si la firma corresponde a la imagen vigente; al cambiarla, el enlace anterior deja de servir."""
    if not re.fullmatch(r"[0-9a-f]{32}-[0-9a-f]{24}", key):
        return None
    evaluator_id = UUID(key[:32])
    profile = await db.get(EvaluatorProfile, evaluator_id)
    photo = (profile.personal_details or {}).get("photo") if profile else None
    return photo if photo and compare_digest(photo_signature(evaluator_id, photo), key[33:]) else None


async def checkout_vehicle_summary(db: AsyncSession, checkout_id: UUID, vehicle_class_id: UUID | None) -> dict:
    row = (await db.execute(select(
        CheckoutQuote.details["vehicle_description"].as_string(), VehicleModel.photo_key,
    ).outerjoin(VehicleModel, checkout_vehicle()).where(CheckoutQuote.id == checkout_id))).one_or_none()
    vehicle = await db.get(VehicleClass, vehicle_class_id) if vehicle_class_id else None
    name = (row[0] or "").strip() if row else ""
    if not name or VIN.search(name):
        name = vehicle.name if vehicle else "Tu vehículo"
    model = model_key(vehicle.code, vehicle.name) if vehicle else None
    return {"name": name[:60], "model": model.removesuffix("-v1") if model else None,
            "photo_url": photo_url(row[1]) if row else None}


async def meeting_address(db: AsyncSession, request_id: UUID) -> str | None:
    """Dirección que escribió el cliente. Solo se le devuelve a él."""
    return await db.scalar(select(func.coalesce(
        Checkout.meeting_address, CheckoutQuote.details["meeting_address"].as_string(),
    )).join(CheckoutQuote, CheckoutQuote.id == Checkout.id).where(Checkout.request_id == request_id))


async def vehicle_card(db: AsyncSession, journey: Journey) -> dict:
    checkout_id = await db.scalar(select(Checkout.id).where(Checkout.request_id == journey.record.request.id))
    if checkout_id is None:
        vehicle = await db.get(VehicleClass, journey.record.rate.vehicle_class_id)
        model = model_key(vehicle.code, vehicle.name)
        return {"name": vehicle.name[:60], "model": model.removesuffix("-v1") if model else None, "photo_url": None}
    return await checkout_vehicle_summary(db, checkout_id, journey.record.rate.vehicle_class_id)


async def estimate(journey: Journey, at: datetime) -> dict[str, int]:
    received = journey.state.received_at if journey.state else None
    if received is None:
        return {}
    result = {"updated_at": int(received.timestamp()), "stale_at": int((received + ESTIMATE_TTL).timestamp())}
    origin, destination = journey.fresh_position(at), journey.destination
    if origin and destination:
        try:
            route = await driving_route(origin, destination)
        except HTTPException:
            return result
        result["minutes"] = max(1, ceil(route.duration_seconds / 60))
    return result
