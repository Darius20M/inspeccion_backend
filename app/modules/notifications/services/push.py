from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import and_, false, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import now
from app.modules.checkout.models.checkout import CheckoutQuote
from app.modules.memberships.models.membership import CompanyMembership
from app.modules.notifications.models.push import PushDelivery, PushDevice
from app.modules.providers.models.provider import Provider
from app.modules.users.models.user import User

EVALUATOR_ALERTS = frozenset({
    "offer", "scheduled_offer", "assigned", "evaluator_message", "evaluator_booking_cancelled", "rescheduled",
    "customer_ready", "offer_closed", "booking_reassigned", "rating",
})

# Android devices with the tracking card receive these moments as a new stage of the card instead of a second notice.
# An iPhone keeps the notice because the customer may have dismissed the card.
JOURNEY_CARD_KINDS = frozenset({"arrival", "report", "booking_cancelled"})
# The search, the assignment and the reminder joined the card in its second version.
CARD_VERSION = 2
SEARCH_CARD_KINDS = frozenset({"live_booking", "live_unfulfilled", "visit_reminder"})
SEARCH_MOMENTS = frozenset({"searching", "assigned", "unfulfilled", "ended"})

COPY = {
    "offer": ("Cliente disponible", "Abre CHEQUEAO para revisar la solicitud antes de que venza."),
    "scheduled_offer": ("Nueva solicitud programada", "Consulta el horario en tu agenda."),
    "scheduled_payment_due": ("Autoriza el pago de tu evaluación", "Abre la reserva en CHEQUEAO para completar la autorización."),
    "company_offer": ("Nueva solicitud para tu empresa", "Consulta la oferta en la bandeja de la empresa."),
    "company_assignment": ("Nueva cita para tu empresa", "Abre la bandeja para asignar un evaluador."),
    "company_update": ("Cambió el horario de una cita", "Consulta la actualización en la bandeja de la empresa."),
    "confirm_offer": ("Un evaluador aceptó tu solicitud", "Abre CHEQUEAO para confirmar la propuesta."),
    "booking": ("Cita confirmada", "Consulta los detalles de tu evaluación."),
    "live_booking": ("Ya tienes evaluador", "Abre CHEQUEAO para ver el seguimiento de tu evaluación."),
    "live_replacing": ("Estamos buscando un reemplazo", "La asignación anterior se canceló. Tu solicitud sigue activa."),
    "live_unfulfilled": ("Tu búsqueda terminó sin asignación", "Abre CHEQUEAO para programar tu evaluación para más tarde."),
    "assigned": ("Tienes una cita asignada", "Consulta los detalles de tu evaluación."),
    "arrival": ("Tu evaluador llegó", "Abre el seguimiento de tu evaluación."),
    "visit_reminder": ("Tu cita es en una hora", "Prepara las llaves, la matrícula y el espacio."),
    "customer_ready": ("El cliente ya preparó el carro", "Todo está listo para tu cita."),
    "customer_message": ("Nuevo mensaje de tu evaluación", "Abre el seguimiento para leer el mensaje."),
    "evaluator_message": ("Nuevo mensaje de tu evaluación", "Abre la cita para leer el mensaje."),
    "evaluator_booking_cancelled": ("El cliente canceló la cita", "Consulta la cancelación en tus notificaciones."),
    "report": ("Tu informe está disponible", "Abre CHEQUEAO para consultar el resultado."),
    "care_reminder": ("Se acerca una reparación pendiente", "Revisa tu plan de cuidado en CHEQUEAO."),
    "rescheduled": ("Cambió el horario de una cita", "Consulta el nuevo horario en tu agenda."),
    "booking_reassigned": ("La empresa reasignó una cita", "Otro evaluador de tu equipo la atenderá."),
    "rating": ("Tienes una nueva calificación", "Un cliente calificó tu evaluación."),
    "evaluator_changed": ("Cambió tu evaluador", "Consulta quién atenderá tu evaluación."),
    "booking_updated": ("Tu cita cambió de horario", "Consulta el nuevo horario de tu evaluación."),
    "booking_cancelled": ("Se canceló tu evaluación", "El evaluador canceló la cita. No se aplicará ningún cargo por la cancelación."),
}


async def enqueue_push(
    db: AsyncSession, users: set[UUID], kind: str, target_id: UUID, *, event_id: UUID | None = None,
    expires_at: datetime | None = None, moment: str | None = None, delay: timedelta = timedelta(),
) -> None:
    settings = get_settings()
    if not users or not settings.expo_push_enabled or (settings.expo_push_evaluator_only and kind not in EVALUATOR_ALERTS):
        return
    timestamp = now()
    expiry = expires_at or timestamp + timedelta(hours=24)
    if expiry <= timestamp:
        return
    event_key = f"{kind}:{event_id or target_id}" + (f":{moment}" if moment else "")
    query = select(PushDevice.token, PushDevice.user_id).where(PushDevice.user_id.in_(users))
    if kind == "journey":
        name = (moment or "").split(":")[0]
        # The reminder is an ordinary notice on iPhone, where an activity only follows something in progress.
        activity = PushDevice.activity_token.is_not(None) if name not in {"upcoming", "ready"} else false()
        query = query.where(or_(PushDevice.journey_card, activity))
        if name in SEARCH_MOMENTS or name in {"upcoming", "ready"}:
            query = query.where(PushDevice.card_version >= CARD_VERSION)
    elif kind in JOURNEY_CARD_KINDS:
        query = query.where(PushDevice.journey_card.is_(False))
    elif kind in SEARCH_CARD_KINDS:
        query = query.where(~and_(PushDevice.journey_card, PushDevice.card_version >= CARD_VERSION))
    devices = await db.execute(query.order_by(PushDevice.token).with_for_update(read=True, key_share=True))
    rows = [
        {"token": token, "user_id": user, "event_key": event_key, "kind": kind, "target_id": target_id,
         "expires_at": expiry, "next_attempt": timestamp + delay, "attempts": 0}
        for token, user in devices
    ]
    if rows:
        await db.execute(insert(PushDelivery).values(rows).on_conflict_do_nothing())


async def journey_push(
    db: AsyncSession, customer_id: UUID, target_id: UUID, moment: str, *, delay: timedelta = timedelta(),
    expires_at: datetime | None = None,
) -> None:
    """Pide actualizar la tarjeta. El worker lee la etapa vigente al enviar, por lo que aquí solo viaja el momento."""
    ttl = {"eta": timedelta(minutes=5), "progress": timedelta(minutes=10), "en_route": timedelta(minutes=30),
           "arrived": timedelta(hours=2), "in_progress": timedelta(hours=2)}.get(moment.split(":")[0], timedelta(hours=24))
    await enqueue_push(db, {customer_id}, "journey", target_id, moment=moment, delay=delay, expires_at=expires_at or now() + ttl)


async def company_push_users(db: AsyncSession, company_id: UUID) -> set[UUID]:
    managers = await db.scalars(select(CompanyMembership.user_id).join(
        User, User.id == CompanyMembership.user_id,
    ).where(CompanyMembership.company_id == company_id, CompanyMembership.active.is_(True),
            CompanyMembership.role.in_(("OWNER", "ADMIN")), User.active.is_(True)))
    return set(managers)


async def customer_booking_push(db: AsyncSession, customer_id: UUID, booking_id: UUID, checkout_id: UUID | None) -> None:
    if not get_settings().expo_push_enabled:
        return
    quote = await db.get(CheckoutQuote, checkout_id) if checkout_id else None
    if quote and quote.timing == "now":
        await enqueue_push(db, {customer_id}, "live_booking", checkout_id, event_id=booking_id)
        await journey_push(db, customer_id, checkout_id, f"assigned:{booking_id}")
    else:
        await enqueue_push(db, {customer_id}, "booking", booking_id)


async def checkout_offer_push(db: AsyncSession, offer, scheduled: bool, *, assign: bool = False) -> None:
    if not get_settings().expo_push_enabled:
        return
    provider = await db.get(Provider, offer.provider_id)
    if provider is None or not provider.active:
        return
    if provider.company_id:
        kind = "company_assignment" if assign else "company_offer"
        await enqueue_push(db, await company_push_users(db, provider.company_id), kind, provider.company_id,
                           event_id=offer.id, expires_at=offer.expires_at)
    elif provider.evaluator_id:
        await enqueue_push(db, {provider.evaluator_id}, "scheduled_offer" if scheduled else "offer", offer.checkout_id,
                           event_id=offer.id, expires_at=offer.expires_at)
