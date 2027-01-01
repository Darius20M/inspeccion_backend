from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import and_, exists, false, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import now
from app.modules.checkout.models.checkout import CheckoutQuote
from app.modules.companies.models.workspace import CompanyAlertSettings
from app.modules.customers.models.customer import CustomerAlertSettings
from app.modules.memberships.models.membership import CompanyMembership
from app.modules.memberships.permissions import ALERT_PERMISSIONS, holds
from app.modules.notifications.models.push import PushDelivery, PushDevice
from app.modules.providers.models.provider import Provider
from app.modules.users.models.user import User

EVALUATOR_ALERTS = frozenset({
    "offer", "scheduled_offer", "assigned", "evaluator_message", "evaluator_booking_cancelled", "rescheduled",
    "customer_ready", "offer_closed", "booking_reassigned", "rating", "platform_cancelled_visit", "withdrawal_paid", "withdrawal_rejected", "tip",
})

# Android devices with the tracking card receive these moments as a new stage of the card instead of a second notice.
# An iPhone keeps the notice because the customer may have dismissed the card.
JOURNEY_CARD_KINDS = frozenset({"arrival", "report", "booking_cancelled"})
# The search, the assignment and the reminder joined the card in its second version.
CARD_VERSION = 2
SEARCH_CARD_KINDS = frozenset({"live_booking", "live_unfulfilled", "visit_reminder"})
SEARCH_MOMENTS = frozenset({"searching", "assigned", "unfulfilled", "ended"})

# What a customer may turn off. A payment to authorize, a cancellation and an assignment always arrive.
CUSTOMER_ALERTS = {
    "journey": "trip", "arrival": "trip", "visit_reminder": "trip",
    "booking_updated": "changes", "evaluator_changed": "changes", "live_replacing": "changes",
    "customer_message": "messages", "workshop_message": "messages",
    "report": "report", "care_reminder": "care",
    "workshop_quote": "quotes", "workshop_nearby": "quotes",
}

# An administrator may replace any of these words. They are kept in the platform settings under this key.
TEXTS_KEY = "texts:push"
COPY = {
    "offer": ("Cliente disponible", "Abre CHEQUEAO para revisar la solicitud antes de que venza."),
    "scheduled_offer": ("Nueva solicitud programada", "Consulta el horario en tu agenda."),
    "scheduled_payment_due": ("Autoriza el pago de tu evaluación", "Abre la reserva en CHEQUEAO para completar la autorización."),
    "company_offer": ("Nueva solicitud para tu empresa", "Consulta la oferta en la bandeja de la empresa."),
    "company_assignment": ("Nueva cita para tu empresa", "Abre la bandeja para asignar un evaluador."),
    "company_update": ("Cambió el horario de una cita", "Consulta la actualización en la bandeja de la empresa."),
    "company_message": ("Mensaje de un cliente", "Abre la conversación para contestarle."),
    "company_review": ("Recibiste una reseña baja", "Léela y responde desde tu equipo."),
    "company_cancelled": ("Un cliente canceló su cita", "Consulta los detalles en tus avisos."),
    "company_report": ("Se entregó un informe", "El cliente ya puede verlo."),
    "company_late": ("Un evaluador va tarde", "Pasó la hora de la cita y no ha llegado. Avísale al cliente."),
    "company_payout": ("Se pidió un retiro", "Consulta el saldo de tu empresa."),
    "company_payout_paid": ("Enviamos tu retiro", "El dinero ya va camino a la cuenta de tu empresa."),
    "company_payout_rejected": ("No pudimos enviar tu retiro", "El dinero volvió al saldo de tu empresa. Revisa tu correo."),
    "company_cancelled_by_admin": ("Chequeao canceló una cita", "Consulta los detalles en tus avisos."),
    "withdrawal_paid": ("Enviamos tu retiro", "El dinero ya va camino a tu cuenta."),
    "withdrawal_rejected": ("No pudimos enviar tu retiro", "El dinero volvió a tu balance. Revisa tu cuenta bancaria."),
    "platform_cancelled_booking": ("Chequeao canceló tu cita", "No se te cobrará nada. Abre la app para ver los detalles."),
    "platform_cancelled_request": ("Chequeao canceló tu solicitud", "No se te cobrará nada. Puedes pedir otra cita cuando quieras."),
    "platform_cancelled_visit": ("Chequeao retiró una cita de tu agenda", "Ya no tienes que ir. Esto no afecta tu historial."),
    "payment_refunded": ("Te devolvimos tu dinero", "El reembolso de tu evaluación ya está en camino."),
    "company_support": ("Chequeao respondió tu caso", "Lee la respuesta en tus avisos."),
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
    "workshop_quote": ("Llegó una cotización", "Compara el precio y elige cuándo llevar tu vehículo."),
    "workshop_message": ("Te escribió el taller", "Abre tu solicitud para leer el mensaje."),
    "workshop_ready": ("Tu vehículo está listo", "Pasa a buscarlo y cuéntanos cómo te fue."),
    "workshop_nearby": ("Ya hay un taller aliado cerca", "Míralo desde tu plan de cuidado."),
    "rescheduled": ("Cambió el horario de una cita", "Consulta el nuevo horario en tu agenda."),
    "booking_reassigned": ("La empresa reasignó una cita", "Otro evaluador de tu equipo la atenderá."),
    "rating": ("Tienes una nueva calificación", "Un cliente calificó tu evaluación."),
    "tip": ("Te dejaron una propina", "Es completa para ti. Mírala en Mis números."),
    "coupon_earned": ("Ganaste un cupón", "Tu amigo recibió su primer informe. Úsalo en tu próxima inspección."),
    "evaluator_changed": ("Cambió tu evaluador", "Consulta quién atenderá tu evaluación."),
    "booking_updated": ("Tu cita cambió de horario", "Consulta el nuevo horario de tu evaluación."),
    "company_cancelled_booking": ("La empresa canceló tu cita", "Abre CHEQUEAO para ver qué sigue."),
    "support_answer": ("Respondimos tu consulta", "Lee la respuesta en Ayuda, Mis consultas."),
    "invoice_ready": ("Tu factura está lista", "Ábrela desde el detalle de tu pago."),
    "booking_cancelled": ("Se canceló tu evaluación", "El evaluador canceló la cita. No se aplicará ningún cargo por la cancelación."),
}


def customer_muted(group: str):
    return exists(select(CustomerAlertSettings.user_id).where(
        CustomerAlertSettings.user_id == PushDevice.user_id, CustomerAlertSettings.muted.contains([group]))).correlate(PushDevice)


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
    if group := CUSTOMER_ALERTS.get(kind):
        query = query.where(~customer_muted(group))
    # Without the tracking card, its moments go back to being notices.
    has_card = and_(PushDevice.journey_card, ~customer_muted("trip"))
    if kind == "journey":
        name = (moment or "").split(":")[0]
        # The reminder is an ordinary notice on iPhone, where an activity only follows something in progress.
        activity = PushDevice.activity_token.is_not(None) if name not in {"upcoming", "ready"} else false()
        query = query.where(or_(PushDevice.journey_card, activity))
        if name in SEARCH_MOMENTS or name in {"upcoming", "ready"}:
            query = query.where(PushDevice.card_version >= CARD_VERSION)
    elif kind in JOURNEY_CARD_KINDS:
        query = query.where(~has_card)
    elif kind in SEARCH_CARD_KINDS:
        query = query.where(~and_(has_card, PushDevice.card_version >= CARD_VERSION))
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


async def company_push_users(db: AsyncSession, company_id: UUID, alert: str = "request") -> set[UUID]:
    """Whoever manages the company and did not turn that notice off."""
    muted = exists(select(CompanyAlertSettings.user_id).where(
        CompanyAlertSettings.company_id == company_id, CompanyAlertSettings.user_id == CompanyMembership.user_id,
        CompanyAlertSettings.muted.contains([alert]))).correlate(CompanyMembership)
    managers = await db.scalars(select(CompanyMembership.user_id).join(
        User, User.id == CompanyMembership.user_id,
    ).where(CompanyMembership.company_id == company_id, CompanyMembership.active.is_(True),
            holds(ALERT_PERMISSIONS.get(alert, "view")), User.active.is_(True), ~muted))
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
