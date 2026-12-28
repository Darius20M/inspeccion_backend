"""Tarjetas del evaluador: la oferta que se responde desde la pantalla bloqueada y el aviso de que el cliente está listo."""

from datetime import datetime, timedelta
from uuid import UUID

import jwt
from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import now, secret
from app.modules.bookings.models.visit import PREPARATION_ITEMS, BookingPreparation
from app.modules.bookings.services.journey import read_journey
from app.modules.bookings.services.visit_details import checkout_vehicle_summary, vehicle_card
from app.modules.checkout.models.checkout import CheckoutPolicy, CheckoutQuote
from app.modules.notifications.models.push import PushDelivery, PushDevice
from app.roles.evaluator import service
from app.roles.evaluator.models import SearchPresence

AUDIENCE = "inspeccion-offer-answer"


class OfferAnswer(BaseModel):
    accepted: bool
    status: str
    booking_id: UUID | None = None
    distance_meters: int | None = None
    arrives_at: datetime | None = None


def issue_offer_token(device: PushDevice, offer_id: UUID, expires_at: datetime) -> str:
    """Solo sirve para responder esta oferta, con la sesión de este teléfono y hasta que venza."""
    return jwt.encode(
        {"sub": str(device.user_id), "sid": str(device.session_id), "offer": str(offer_id),
         "iss": f"inspeccion:{get_settings().app_env}", "aud": AUDIENCE, "iat": now(), "exp": expires_at},
        secret("jwt_secret"), algorithm="HS256",
    )


async def answer_offer(db: AsyncSession, token: str, accept: bool) -> OfferAnswer:
    try:
        claims = jwt.decode(token, secret("jwt_secret"), algorithms=["HS256"], audience=AUDIENCE,
                            issuer=f"inspeccion:{get_settings().app_env}",
                            options={"require": ["exp", "iat", "sub", "sid", "offer"]})
        user_id, session_id, offer_id = (UUID(claims[key]) for key in ("sub", "sid", "offer"))
    except (jwt.InvalidTokenError, ValueError, TypeError, AttributeError):
        raise HTTPException(401, detail={"code": "INVALID_OFFER_TOKEN"}) from None
    await service.authorize_session(db, user_id, session_id)
    presence = await db.get(SearchPresence, user_id)
    if presence is None:
        raise HTTPException(409, detail={"code": "SEARCH_NOT_ACTIVE"})
    search_id = presence.search_id
    if not accept:
        await service.decline(db, user_id, session_id, offer_id, search_id)
        return OfferAnswer(accepted=False, status="declined")
    result = await service.accept(db, user_id, session_id, offer_id, search_id)
    route = result.route
    return OfferAnswer(accepted=True, status=result.status, booking_id=result.booking_id,
                       distance_meters=route.distance_meters if route else result.request.distance_meters,
                       arrives_at=now() + timedelta(seconds=route.duration_seconds) if route else None)


async def offer_card(db: AsyncSession, job: PushDelivery, device: PushDevice) -> dict | None:
    presence = await db.get(SearchPresence, job.user_id)
    # Only the phone that is searching can answer, so any other device keeps the ordinary notice.
    if not service.is_active(presence, device.session_id):
        return None
    record = await service.checkout_record(db, job.user_id, UUID(job.event_key.split(":", 1)[1]))
    if record is None:
        return None
    try:
        request = await service.checkout_view(db, record, presence)
    except HTTPException:
        return None
    vehicle_class = await db.scalar(select(CheckoutPolicy.vehicle_class_id).join(
        CheckoutQuote, CheckoutQuote.policy_id == CheckoutPolicy.id).where(CheckoutQuote.id == job.target_id))
    vehicle = await checkout_vehicle_summary(db, job.target_id, vehicle_class)
    return {
        "stage": "offer", "offer": str(request.id), "vehicle": vehicle["name"],
        **({"model": vehicle["model"]} if vehicle["model"] else {}),
        "customer": request.customer_name, "service": request.selection.service_name, "modality": request.selection.modality,
        "distance": request.distance_meters, "amount": request.amount_minor, "currency": request.currency,
        "offered_at": int(request.notified_at.timestamp()), "expires_at": int(request.expires_at.timestamp()),
        "answer": issue_offer_token(device, request.id, request.expires_at),
    }


async def ready_card(db: AsyncSession, job: PushDelivery) -> dict | None:
    try:
        journey = await read_journey(db, job.target_id, job.user_id)
    except HTTPException:
        return None
    row = await db.get(BookingPreparation, job.target_id)
    if not journey.evaluator or journey.record.request.status != "confirmed" or journey.inspection or not (row and row.ready_at):
        return None
    vehicle = await vehicle_card(db, journey)
    return {
        "stage": "customer_ready", "starts_at": int(journey.record.quote.starts_at.timestamp()),
        "items": ",".join(key for key in PREPARATION_ITEMS if getattr(row, key)), "vehicle": vehicle["name"],
        **({"model": vehicle["model"]} if vehicle["model"] else {}),
    }
