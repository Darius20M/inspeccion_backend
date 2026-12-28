"""Contenido de la tarjeta de seguimiento, compuesto al enviar para que un aviso tardío nunca muestre una etapa vieja."""

import re
from datetime import datetime, timedelta
from math import ceil

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.maps.client import driving_route
from app.modules.bookings.services.journey import Journey, read_journey
from app.modules.catalog.models.service_type import VehicleClass
from app.modules.checkout.models.checkout import Checkout, CheckoutQuote
from app.modules.inspections.models.report import InspectionReport
from app.modules.inspections.twin import model_key
from app.modules.notifications.models.push import PushDelivery, PushDevice

# Without a newer position the phone drops the estimate by itself, even offline.
ESTIMATE_TTL = timedelta(minutes=5)
VIN = re.compile(r"\b[A-HJ-NPR-Z0-9]{17}\b", re.IGNORECASE)


def short_name(name: str) -> str:
    first, *rest = name.split() or [""]
    return f"{first} {rest[0][0]}." if rest else first


async def vehicle_summary(db: AsyncSession, journey: Journey) -> dict[str, str]:
    vehicle = await db.get(VehicleClass, journey.record.rate.vehicle_class_id)
    description = await db.scalar(select(CheckoutQuote.details["vehicle_description"].as_string()).join(
        Checkout, Checkout.id == CheckoutQuote.id,
    ).where(Checkout.request_id == journey.record.request.id))
    name = (description or "").strip()
    if not name or VIN.search(name):
        name = vehicle.name
    model = model_key(vehicle.code, vehicle.name)
    return {"vehicle": name[:60], **({"model": model.removesuffix("-v1")} if model else {})}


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


async def journey_card(db: AsyncSession, job: PushDelivery, device: PushDevice, at: datetime) -> dict | None:
    try:
        journey = await read_journey(db, job.target_id, job.user_id, include_progress=True)
    except HTTPException:
        return None
    if not journey.customer:
        return None
    moment = job.event_key.split(":")[2]
    status = journey.view(at).status
    card: dict = {"name": short_name(journey.record.booking.evaluator_name)}
    if status == "cancelled":
        # A closed booking only removes its card. The cancellation the customer must know about has its own event.
        card = {"stage": "cancelled" if moment == "cancelled" else "closed"}
    elif status == "completed":
        ready = await db.scalar(select(InspectionReport.id).where(
            InspectionReport.inspection_id == journey.inspection.id, InspectionReport.status == "ready",
        ).limit(1))
        if ready is None:
            return None
        card["stage"] = "report"
    elif status == "in_progress":
        card["stage"] = status
        if journey.inspection_progress:
            card |= {"recorded": journey.inspection_progress.recorded, "total": journey.inspection_progress.total}
    elif not journey.home or status == "assigned":
        return None
    else:
        card["stage"] = status
        if status == "en_route":
            card |= await estimate(journey, at)
            if moment == "eta" and "minutes" not in card:
                return None
    if device.journey_vehicle and card["stage"] != "closed":
        card |= await vehicle_summary(db, journey)
    # The phone keeps the highest sequence, so messages that arrive out of order are ignored.
    return {**card, "seq": int(at.timestamp() * 1000)}
