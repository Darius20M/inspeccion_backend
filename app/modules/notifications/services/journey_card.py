"""Contenido de la tarjeta de seguimiento, compuesto al enviar para que un aviso tardío nunca muestre una etapa vieja."""

from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.journey import BookingJourney
from app.modules.bookings.models.visit import BookingPreparation
from app.modules.bookings.services.journey import Journey, read_journey
from app.modules.bookings.services.visit_details import (
    checkout_vehicle_summary, estimate, evaluator_card, short_name, vehicle_card,
)
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.checkout.models.checkout import Checkout, CheckoutPolicy, CheckoutQuote
from app.modules.inspections.models.inspection import Inspection, InspectionTemplate
from app.modules.inspections.models.report import InspectionReport
from app.modules.notifications.models.push import PushDelivery, PushDevice
from app.modules.notifications.services.push import CARD_VERSION, SEARCH_MOMENTS


def moment_of(job: PushDelivery) -> str:
    return job.event_key.split(":")[2]


def vehicle_fields(vehicle: dict) -> dict[str, str]:
    return {"vehicle": vehicle["name"], **({"model": vehicle["model"]} if vehicle["model"] else {})}


async def evaluator_fields(db: AsyncSession, evaluator_id) -> dict:
    evaluator = await evaluator_card(db, evaluator_id)
    return {**({"photo": evaluator.photo} if evaluator.photo else {}),
            **({"rating": evaluator.rating} if evaluator.rating is not None else {})}


async def report_result(db: AsyncSession, inspection: Inspection) -> dict[str, int]:
    fields = await db.scalar(select(InspectionTemplate.fields).where(InspectionTemplate.id == inspection.template_id)) or []
    values = [inspection.answers.get(field["key"], {}).get("value") for field in fields if field["kind"] == "check"]
    return {"passed": values.count("pass"), "failed": values.count("fail")}


async def search_card(db: AsyncSession, job: PushDelivery, device: PushDevice) -> dict | None:
    """Búsqueda inmediata: la tarjeta pertenece a la solicitud hasta que comienza el trayecto."""
    row = (await db.execute(select(Checkout, CheckoutQuote, CheckoutPolicy.vehicle_class_id).join(
        CheckoutQuote, CheckoutQuote.id == Checkout.id,
    ).join(CheckoutPolicy, CheckoutPolicy.id == CheckoutQuote.policy_id).where(
        Checkout.id == job.target_id, CheckoutQuote.customer_id == job.user_id, CheckoutQuote.timing == "now",
    ))).one_or_none()
    if row is None:
        return None
    checkout, quote, vehicle_class = row
    if checkout.status in {"searching", "awaiting_assignment"}:
        card: dict = {"stage": "searching"}
    elif checkout.status == "unfulfilled":
        card = {"stage": "unfulfilled"}
    elif checkout.status == "assigned":
        assigned = (await db.execute(select(Booking, CalendarBlock.evaluator_id).join(
            CalendarBlock, CalendarBlock.id == Booking.calendar_block_id,
        ).outerjoin(BookingJourney, BookingJourney.booking_id == Booking.id).outerjoin(
            Inspection, Inspection.booking_id == Booking.id,
        ).where(Booking.request_id == checkout.request_id, CalendarBlock.status == "confirmed",
                BookingJourney.departed_at.is_(None), Inspection.id.is_(None)))).one_or_none()
        if assigned is None:
            return None
        card = {"stage": "assigned", "name": short_name(assigned[0].evaluator_name),
                **await evaluator_fields(db, assigned.evaluator_id)}
        if quote.details["modality"] != "home":
            card["modality"] = "center"
    else:
        return {"stage": "closed"}
    if device.journey_vehicle:
        card |= vehicle_fields(await checkout_vehicle_summary(db, checkout.id, vehicle_class))
    return card


async def trip_card(db: AsyncSession, job: PushDelivery, device: PushDevice, at: datetime) -> dict | None:
    try:
        journey: Journey = await read_journey(db, job.target_id, job.user_id, include_progress=True)
    except HTTPException:
        return None
    if not journey.customer:
        return None
    moment = moment_of(job)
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
        if device.journey_result:
            card |= await report_result(db, journey.inspection)
    elif status == "in_progress":
        card["stage"] = status
        if journey.inspection_progress:
            card |= {"recorded": journey.inspection_progress.recorded, "total": journey.inspection_progress.total}
    elif not journey.home:
        return None
    elif status == "assigned":
        preparation = await db.get(BookingPreparation, job.target_id)
        if moment == "ready":
            card = {"stage": "closed"}
        elif moment != "upcoming" or journey.record.quote.starts_at <= at or (preparation and preparation.ready_at):
            return None
        else:
            card |= {"stage": "upcoming", "starts_at": int(journey.record.quote.starts_at.timestamp())}
    elif moment in {"upcoming", "ready"}:
        return None
    else:
        card["stage"] = status
        if status == "en_route":
            card |= await estimate(journey, at)
            if moment == "eta" and "minutes" not in card:
                return None
    if card["stage"] == "closed":
        return card
    if device.card_version >= CARD_VERSION:
        if card["stage"] in {"upcoming", "en_route", "arrived"}:
            card |= await evaluator_fields(db, journey.record.block.evaluator_id)
        if journey.immediate:
            # The card of the search becomes the card of this booking.
            replaced = await db.scalar(select(Checkout.id).where(Checkout.request_id == journey.record.request.id))
            if replaced:
                card["replaces"] = str(replaced)
    if device.journey_vehicle:
        card |= vehicle_fields(await vehicle_card(db, journey))
    return card


async def journey_card(db: AsyncSession, job: PushDelivery, device: PushDevice, at: datetime) -> dict | None:
    card = (await search_card(db, job, device) if moment_of(job) in SEARCH_MOMENTS
            else await trip_card(db, job, device, at))
    # The phone keeps the highest sequence, so messages that arrive out of order are ignored.
    return {**card, "seq": int(at.timestamp() * 1000)} if card else None
