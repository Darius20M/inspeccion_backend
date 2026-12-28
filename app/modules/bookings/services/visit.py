"""Compartir el seguimiento por enlace y preparar la cita.

El enlace es para quien tiene el vehículo o para un familiar: muestra la etapa, los minutos, el evaluador y el
vehículo. Nunca lleva la dirección, la posición, los precios ni el resultado.
"""
import re
from base64 import urlsafe_b64encode
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from hmac import digest
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now, secret
from app.modules.auth.repositories.authentication import audit
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.journey import BookingJourney
from app.modules.bookings.models.visit import PREPARATION_ITEMS, BookingJourneyShare, BookingPreparation
from app.modules.bookings.schemas.visit import (
    JourneyShareView, PreparationInput, PreparationView, PublicEvaluator, PublicJourneyView, PublicVehicle,
)
from app.modules.bookings.services.journey import Journey, read_journey
from app.modules.bookings.services.visit_details import evaluator_card, estimate, short_name, vehicle_card
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.checkout.models.checkout import Checkout, CheckoutQuote
from app.modules.inspections.models.inspection import Inspection, InspectionTemplate
from app.modules.inspections.twin import mapped
from app.modules.markets.models.market import Market
from app.modules.notifications.services.push import enqueue_push, journey_push
from app.modules.pricing.models.rate import Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.repositories.inspection_request import request_records

TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]{32}$")
# After the visit ends the page only says so, and then the link stops working.
CLOSING_TIME = timedelta(hours=24)
# Visitors refresh the page often. One route query per booking and minute is enough for all of them.
ESTIMATE_CACHE = timedelta(seconds=60)
_estimates: dict[UUID, tuple[datetime, dict[str, int]]] = {}
REMINDER_LEAD = timedelta(hours=1)
SCAN_INTERVAL = timedelta(minutes=1)
_next_scan: datetime | None = None


def share_token(share_id: UUID) -> str:
    value = digest(secret("otp_secret").encode(), f"journey-share:{share_id}".encode(), "sha256")
    return urlsafe_b64encode(value[:24]).decode()


def token_hash(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def utc(value: datetime | None) -> datetime | None:
    return value.astimezone(UTC) if value else None


def share_view(share: BookingJourneyShare) -> JourneyShareView:
    return JourneyShareView(id=share.id, audience=share.audience, token=share_token(share.id), created_at=utc(share.created_at),
                            view_count=share.view_count, last_viewed_at=utc(share.last_viewed_at))


async def customer_visit(db: AsyncSession, booking_id: UUID, customer_id: UUID, *, lock: bool = False) -> Journey:
    journey = await read_journey(db, booking_id, customer_id, lock=lock)
    if not journey.customer or not journey.home:
        raise HTTPException(404, detail={"code": "BOOKING_NOT_FOUND"})
    return journey


def closed_at(journey: Journey) -> datetime:
    """Momento desde el que el enlace deja de abrir."""
    if journey.record.request.status != "confirmed":
        return journey.record.request.cancelled_at or journey.record.quote.ends_at
    if journey.inspection:
        if journey.inspection.status == "submitted":
            return journey.inspection.submitted_at + CLOSING_TIME
        return journey.inspection.started_at + 2 * CLOSING_TIME
    return journey.record.quote.ends_at + CLOSING_TIME


async def active_shares(db: AsyncSession, booking_id: UUID) -> list[JourneyShareView]:
    rows = await db.scalars(select(BookingJourneyShare).where(
        BookingJourneyShare.booking_id == booking_id, BookingJourneyShare.revoked_at.is_(None),
    ).order_by(BookingJourneyShare.created_at, BookingJourneyShare.id))
    return [share_view(row) for row in rows]


async def list_shares(db: AsyncSession, booking_id: UUID, customer_id: UUID) -> list[JourneyShareView]:
    journey = await customer_visit(db, booking_id, customer_id)
    return await active_shares(db, booking_id) if closed_at(journey) > now() else []


async def create_share(db: AsyncSession, booking_id: UUID, customer_id: UUID, audience: str) -> JourneyShareView:
    """Un enlace por destinatario: pedirlo otra vez devuelve el mismo."""
    journey = await customer_visit(db, booking_id, customer_id, lock=True)
    if journey.record.request.status != "confirmed" or (journey.inspection and journey.inspection.status == "submitted"):
        raise HTTPException(409, detail={"code": "JOURNEY_NOT_ACTIVE"})
    existing = await db.scalar(select(BookingJourneyShare).where(
        BookingJourneyShare.booking_id == booking_id, BookingJourneyShare.audience == audience,
        BookingJourneyShare.revoked_at.is_(None),
    ))
    if existing is None:
        share_id = uuid4()
        existing = BookingJourneyShare(id=share_id, booking_id=booking_id, created_by=customer_id, audience=audience,
                                       token_hash=token_hash(share_token(share_id)), created_at=now(), view_count=0)
        db.add(existing)
        await db.flush()
        audit(db, "journey_shared", customer_id, share_id)
    return share_view(existing)


async def revoke_share(db: AsyncSession, booking_id: UUID, share_id: UUID, customer_id: UUID) -> None:
    await customer_visit(db, booking_id, customer_id)
    share = await db.scalar(select(BookingJourneyShare).where(
        BookingJourneyShare.id == share_id, BookingJourneyShare.booking_id == booking_id,
    ).with_for_update())
    if share is None:
        raise HTTPException(404, detail={"code": "JOURNEY_SHARE_NOT_FOUND"})
    if share.revoked_at is None:
        share.revoked_at = now()
        audit(db, "journey_share_revoked", customer_id, share.id)


async def shared_estimate(journey: Journey, at: datetime) -> dict[str, int]:
    booking_id = journey.record.booking.id
    cached = _estimates.get(booking_id)
    if cached and at - cached[0] < ESTIMATE_CACHE:
        return cached[1]
    value = await estimate(journey, at)
    for key, (saved, _) in list(_estimates.items()):
        if at - saved >= ESTIMATE_CACHE:
            _estimates.pop(key, None)
    _estimates[booking_id] = (at, value)
    return value


async def market_timezone(db: AsyncSession, journey: Journey) -> str:
    return await db.scalar(select(Market.timezone).where(Market.id == journey.record.quote.market_id))


async def visit_people(db: AsyncSession, journey: Journey) -> dict:
    evaluator = await evaluator_card(db, journey.record.block.evaluator_id)
    return {
        "evaluator": PublicEvaluator(name=short_name(journey.record.booking.evaluator_name), rating=evaluator.rating,
                                     photo_url=evaluator.photo),
        "vehicle": PublicVehicle(**await vehicle_card(db, journey)),
    }


async def public_journey(db: AsyncSession, token: str, *, opened: bool) -> PublicJourneyView:
    share = await db.scalar(select(BookingJourneyShare).where(
        BookingJourneyShare.token_hash == token_hash(token),
    )) if TOKEN_PATTERN.fullmatch(token) else None
    if share is None:
        raise HTTPException(404, detail={"code": "JOURNEY_SHARE_NOT_FOUND"})
    if share.revoked_at is not None:
        raise HTTPException(410, detail={"code": "JOURNEY_SHARE_REVOKED"})
    at = now()
    try:
        journey = await customer_visit(db, share.booking_id, share.created_by)
    except HTTPException:
        raise HTTPException(410, detail={"code": "JOURNEY_SHARE_ENDED"}) from None
    if closed_at(journey) <= at:
        raise HTTPException(410, detail={"code": "JOURNEY_SHARE_ENDED"})
    status = journey.view(at).status
    card = await shared_estimate(journey, at) if status == "en_route" else {}
    progress = None
    reviewed: list[str] = []
    if journey.inspection:
        fields = await db.scalar(select(InspectionTemplate.fields).where(
            InspectionTemplate.id == journey.inspection.template_id)) or []
        reviewed = list(dict.fromkeys(mapped(field)["system"] for field in fields))
        if status == "in_progress":
            progress = (sum(field["key"] in journey.inspection.answers for field in fields), len(fields))
    view = PublicJourneyView(
        status=status, audience=share.audience, starts_at=utc(journey.record.quote.starts_at),
        timezone=await market_timezone(db, journey), minutes=card.get("minutes"),
        updated_at=datetime.fromtimestamp(card["updated_at"], UTC) if card.get("updated_at") else None,
        recorded=progress[0] if progress else None, total=progress[1] if progress else None, reviewed=reviewed,
        **await visit_people(db, journey),
    )
    await db.execute(update(BookingJourneyShare).where(BookingJourneyShare.id == share.id).values(
        last_viewed_at=at, **({"view_count": BookingJourneyShare.view_count + 1} if opened else {}),
    ))
    return view


def preparation_open(journey: Journey, at: datetime) -> bool:
    return (journey.record.request.status == "confirmed" and journey.inspection is None
            and not (journey.state and journey.state.arrived_at) and at < journey.record.quote.ends_at)


async def preparation_view(db: AsyncSession, journey: Journey) -> PreparationView:
    row = await db.get(BookingPreparation, journey.record.booking.id, populate_existing=True)
    return PreparationView(
        booking_id=journey.record.booking.id, starts_at=utc(journey.record.quote.starts_at),
        timezone=await market_timezone(db, journey), editable=preparation_open(journey, now()),
        **{key: bool(row and getattr(row, key)) for key in PREPARATION_ITEMS},
        ready_at=utc(row.ready_at) if row else None, **await visit_people(db, journey),
    )


async def save_preparation(db: AsyncSession, booking_id: UUID, customer_id: UUID, data: PreparationInput) -> PreparationView:
    journey = await customer_visit(db, booking_id, customer_id, lock=True)
    at = now()
    if not preparation_open(journey, at):
        raise HTTPException(409, detail={"code": "JOURNEY_NOT_ACTIVE"})
    row = await db.get(BookingPreparation, booking_id)
    first = data.ready and (row is None or row.ready_at is None)
    items = {key: getattr(data, key) for key in PREPARATION_ITEMS}
    values = {**items, "ready_at": (row.ready_at if row and row.ready_at else at) if data.ready else None, "updated_at": at}
    await db.execute(insert(BookingPreparation).values(booking_id=booking_id, **values).on_conflict_do_update(
        index_elements=[BookingPreparation.booking_id], set_=values,
    ))
    if first:
        # The evaluator hears about it once per appointment time, even if the customer edits the list later.
        await enqueue_push(db, {journey.record.block.evaluator_id}, "customer_ready", booking_id,
                           moment=str(int(journey.record.quote.starts_at.timestamp())), expires_at=journey.record.quote.ends_at)
        await journey_push(db, customer_id, booking_id, f"ready:{int(at.timestamp())}")
    return await preparation_view(db, journey)


async def forget_preparation(db: AsyncSession, booking_id: UUID) -> None:
    """Al mover la cita, lo que estaba listo deja de contar para el nuevo horario."""
    await db.execute(delete(BookingPreparation).where(BookingPreparation.booking_id == booking_id))


async def send_visit_reminders(db: AsyncSession) -> bool:
    """Avisa una hora antes de una cita agendada. El identificador del aviso incluye la hora, así que no se repite."""
    global _next_scan
    at = now()
    if _next_scan is not None and at < _next_scan:
        return False
    _next_scan = at + SCAN_INTERVAL
    rows = await db.execute(
        request_records().with_only_columns(Booking.id, Quote.customer_id, Quote.starts_at)
        .outerjoin(Checkout, Checkout.request_id == InspectionRequest.id)
        .outerjoin(CheckoutQuote, CheckoutQuote.id == Checkout.id)
        .outerjoin(Inspection, Inspection.booking_id == Booking.id)
        .outerjoin(BookingJourney, BookingJourney.booking_id == Booking.id)
        .outerjoin(BookingPreparation, BookingPreparation.booking_id == Booking.id)
        .where(InspectionRequest.status == "confirmed", CalendarBlock.status == "confirmed",
               Quote.center_id.is_(None), Quote.starts_at > at, Quote.starts_at <= at + REMINDER_LEAD,
               or_(InspectionRequest.scheduled_publication.is_(True), CheckoutQuote.timing == "scheduled"),
               Inspection.id.is_(None), BookingJourney.departed_at.is_(None), BookingPreparation.ready_at.is_(None),
               # Booked at the last minute: the confirmation already said when it is.
               Booking.confirmed_at <= at - timedelta(minutes=15))
    )
    for booking_id, customer_id, starts_at in rows.all():
        moment = str(int(starts_at.timestamp()))
        await enqueue_push(db, {customer_id}, "visit_reminder", booking_id, moment=moment, expires_at=starts_at)
        await journey_push(db, customer_id, booking_id, f"upcoming:{moment}", expires_at=starts_at)
    return False
