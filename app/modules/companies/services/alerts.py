"""Avisos de la empresa. La lista sale de lo que ya pasó, así que nunca se contradice con las citas."""
from datetime import datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import now
from app.modules.auth.services.otp import enqueue
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.journey import BookingJourney, BookingMessage
from app.modules.bookings.models.reschedule import BookingReschedule
from app.modules.bookings.models.support_case import BookingSupportCase
from app.modules.checkout.repositories.activity_vehicles import appointment_vehicles
from app.modules.companies.models.company import Company
from app.modules.companies.models.workspace import CompanyAlertSettings
from app.modules.companies.schemas.workspace import AlertSettings, CompanyAlert, CompanyAlerts
from app.modules.inspections.models.inspection import Inspection
from app.modules.inspections.models.rating import InspectionRating
from app.modules.markets.models.market import Market
from app.modules.memberships.models.membership import CompanyMembership
from app.modules.memberships.permissions import ALERT_PERMISSIONS, granted, holds
from app.modules.notifications.services.push import company_push_users, enqueue_push
from app.modules.payments.models.withdrawal import Withdrawal
from app.modules.pricing.models.rate import ProviderRate, Quote
from app.modules.providers.models.provider import Provider
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.repositories.company_payments import provider_market
from app.modules.users.models.user import User

SHOWN_DAYS = 14
SHOWN_ALERTS = 40
LOW_RATING = 3
LATE_AFTER = timedelta(minutes=5)
# Past this it is no longer a delay the company can fix with a call.
LATE_UNTIL = timedelta(hours=3)
EMAIL_HOUR = 7


def late_visits(timestamp: datetime):
    """Home appointments whose time passed without the evaluator arriving."""
    return and_(InspectionRequest.status == "confirmed", ProviderRate.modality == "home", Inspection.id.is_(None),
                BookingJourney.arrived_at.is_(None), Quote.starts_at <= timestamp - LATE_AFTER, Quote.starts_at > timestamp - LATE_UNTIL)


def appointments(company_id: UUID | None = None):
    customer = User.__table__.alias("customer")
    query = (select(InspectionRequest.id.label("request_id"), InspectionRequest.company_id, InspectionRequest.status, InspectionRequest.created_at,
                    InspectionRequest.cancelled_at, InspectionRequest.cancelled_by_kind, Quote.id.label("quote_id"), Quote.starts_at,
                    ProviderRate.modality, customer.c.full_name.label("customer"), Booking.id.label("booking_id"), Booking.evaluator_name,
                    BookingJourney.arrived_at, Inspection.status.label("inspection"), Inspection.submitted_at, InspectionRating)
             .join(Quote, Quote.id == InspectionRequest.quote_id).join(ProviderRate, ProviderRate.id == Quote.rate_id)
             .join(customer, customer.c.id == Quote.customer_id).outerjoin(Booking, Booking.request_id == InspectionRequest.id)
             .outerjoin(BookingJourney, BookingJourney.booking_id == Booking.id).outerjoin(Inspection, Inspection.booking_id == Booking.id)
             .outerjoin(InspectionRating, InspectionRating.booking_id == Booking.id))
    return query.where(InspectionRequest.company_id == company_id) if company_id else query


async def read_settings(db: AsyncSession, company_id: UUID, user_id: UUID) -> CompanyAlertSettings:
    return await db.get(CompanyAlertSettings, (company_id, user_id)) or CompanyAlertSettings(
        company_id=company_id, user_id=user_id, muted=[], daily_email=False, read_at=None)


async def save_settings(db: AsyncSession, company_id: UUID, user_id: UUID, **values) -> None:
    await db.execute(insert(CompanyAlertSettings).values(company_id=company_id, user_id=user_id, **values).on_conflict_do_update(
        index_elements=[CompanyAlertSettings.company_id, CompanyAlertSettings.user_id], set_=values))


async def company_alerts(db: AsyncSession, company_id: UUID, user_id: UUID) -> CompanyAlerts:
    timestamp = now()
    since = timestamp - timedelta(days=SHOWN_DAYS)
    provider_id, timezone, currency = await provider_market(db, company_id)
    settings = await read_settings(db, company_id, user_id)
    muted = set(settings.muted)
    alerts: list[CompanyAlert] = []

    def add(kind: str, key: object, at: datetime, **details) -> None:
        if kind not in muted and at >= since:
            unread = settings.read_at is None or at > settings.read_at
            alerts.append(CompanyAlert(id=f"{kind}:{key}", kind=kind, at=at, unread=unread, **details))

    query = appointments(company_id)
    rows = (await db.execute(query.where(or_(
        InspectionRequest.created_at >= since, InspectionRequest.cancelled_at >= since, Inspection.submitted_at >= since,
        InspectionRating.created_at >= since, Quote.starts_at >= since,
    )).order_by(InspectionRequest.created_at.desc()).limit(300))).all()
    vehicles = await appointment_vehicles(db, [row.quote_id for row in rows])
    details, bookings = {}, {}
    for row in rows:
        details[row.request_id] = about = {
            "request_id": row.request_id, "booking_id": row.booking_id, "customer_name": row.customer, "evaluator_name": row.evaluator_name,
            "vehicle_description": vehicles.get(row.quote_id, {}).get("vehicle_description"), "starts_at": row.starts_at}
        if row.booking_id:
            bookings[row.booking_id] = about
        if row.status == "awaiting_assignment" and row.starts_at > timestamp:
            add("request", row.request_id, row.created_at, **about)
        if row.status == "cancelled" and row.cancelled_by_kind == "customer":
            add("cancelled", row.request_id, row.cancelled_at, **about)
        if row.inspection == "submitted":
            add("report", row.booking_id, row.submitted_at, **about)
        if (row.status == "confirmed" and row.modality == "home" and row.inspection is None and row.arrived_at is None
                and timestamp - LATE_UNTIL < row.starts_at <= timestamp - LATE_AFTER):
            add("late", row.booking_id, row.starts_at + LATE_AFTER, **about)
        rating = row.InspectionRating
        if rating and rating.stars <= LOW_RATING:
            add("review", row.booking_id, rating.created_at, **about, stars=rating.stars, replied=rating.reply is not None,
                text=rating.comment if rating.publish_comment and not rating.hidden_at else None)

    if bookings:
        changes = await db.scalars(select(BookingReschedule).where(BookingReschedule.booking_id.in_(bookings), BookingReschedule.created_at >= since))
        for change in changes:
            add("cancelled", change.id, change.created_at, rescheduled=True, **{**bookings[change.booking_id], "starts_at": change.starts_at})
        latest = (select(BookingMessage.booking_id, BookingMessage.id, BookingMessage.body, BookingMessage.created_at)
                  .join(Booking, Booking.id == BookingMessage.booking_id).join(InspectionRequest, InspectionRequest.id == Booking.request_id)
                  .join(Quote, Quote.id == InspectionRequest.quote_id)
                  .where(BookingMessage.booking_id.in_(bookings), BookingMessage.sender_id == Quote.customer_id, BookingMessage.created_at >= since)
                  .distinct(BookingMessage.booking_id).order_by(BookingMessage.booking_id, BookingMessage.created_at.desc()))
        for message in await db.execute(latest):
            add("message", message.id, message.created_at, text=message.body[:160], **bookings[message.booking_id])
        answered = await db.scalars(select(BookingSupportCase).where(
            BookingSupportCase.company_id == company_id, BookingSupportCase.booking_id.in_(bookings), BookingSupportCase.resolved_at >= since))
        for case in answered:
            add("support", case.id, case.resolved_at, text=case.response, **bookings[case.booking_id])
    if provider_id:
        for item in await db.scalars(select(Withdrawal).where(Withdrawal.provider_id == provider_id, Withdrawal.created_at >= since)):
            add("payout", item.id, item.created_at, amount_minor=item.gross_minor - item.fee_minor, currency=item.currency or currency, last4=item.last4)
    member = await db.get_one(CompanyMembership, (company_id, user_id))
    names = granted(member)
    alerts = [alert for alert in alerts if ALERT_PERMISSIONS.get(alert.kind, "view") in names]
    alerts.sort(key=lambda alert: alert.at, reverse=True)
    return CompanyAlerts(timezone=timezone, unread=sum(alert.unread for alert in alerts), alerts=alerts[:SHOWN_ALERTS],
                         settings=AlertSettings(muted=settings.muted, daily_email=settings.daily_email))


async def alert_managers(db: AsyncSession, company_id: UUID | None, alert: str, kind: str, event_id: UUID, *,
                         exclude: UUID | None = None, expires_at: datetime | None = None) -> None:
    """A push for everyone who manages the company, except whoever turned that notice off."""
    if company_id is None or not get_settings().expo_push_enabled:
        return
    users = await company_push_users(db, company_id, alert) - {exclude}
    await enqueue_push(db, users, kind, company_id, event_id=event_id, expires_at=expires_at)


async def alert_booking_company(db: AsyncSession, booking_id: UUID, alert: str, kind: str, event_id: UUID | None = None) -> None:
    if not get_settings().expo_push_enabled:
        return
    company_id = await db.scalar(select(InspectionRequest.company_id).join(Booking, Booking.request_id == InspectionRequest.id)
                                 .where(Booking.id == booking_id))
    await alert_managers(db, company_id, alert, kind, event_id or booking_id)


async def alert_late_visits(db: AsyncSession) -> None:
    """Runs again and again: the push queue keeps only one notice per appointment."""
    if not get_settings().expo_push_enabled:
        return
    timestamp = now()
    rows = await db.execute(appointments().where(InspectionRequest.company_id.is_not(None), late_visits(timestamp)))
    for row in rows.all():
        await alert_managers(db, row.company_id, "late", "company_late", row.booking_id, expires_at=row.starts_at + LATE_UNTIL)


async def send_daily_summaries(db: AsyncSession) -> None:
    """One email each morning, at seven where the company is, for whoever asked for it."""
    settings = get_settings()
    if not (settings.mail_encryption_key and settings.smtp_from):
        return
    timestamp = now()
    rows = (await db.execute(
        select(CompanyAlertSettings, User.email, Company.brand_name, Market.timezone)
        .join(User, User.id == CompanyAlertSettings.user_id).join(Company, Company.id == CompanyAlertSettings.company_id)
        .join(CompanyMembership, and_(CompanyMembership.company_id == Company.id, CompanyMembership.user_id == User.id))
        .join(Provider, Provider.company_id == Company.id).join(Market, Market.id == Provider.market_id)
        .where(CompanyAlertSettings.daily_email.is_(True), User.active.is_(True), Company.status == "approved",
               CompanyMembership.active.is_(True), holds("view"),
               CompanyAlertSettings.last_email_on.is_distinct_from(func.date(func.timezone(Market.timezone, timestamp))),
               func.extract("hour", func.timezone(Market.timezone, timestamp)) >= EMAIL_HOUR,
               func.extract("hour", func.timezone(Market.timezone, timestamp)) < 12)
        .limit(20).with_for_update(of=CompanyAlertSettings, skip_locked=True))).all()
    for row, email, name, timezone in rows:
        zone = ZoneInfo(timezone)
        today = timestamp.astimezone(zone).date()
        start = datetime.combine(today, time.min, zone)
        counts = (await db.execute(select(
            func.count().filter(InspectionRequest.status == "awaiting_assignment", Quote.starts_at > timestamp).label("waiting"),
            func.count().filter(InspectionRequest.status == "confirmed", Quote.starts_at >= start, Quote.starts_at < start + timedelta(days=1)).label("today"),
            func.count().filter(Inspection.submitted_at >= start - timedelta(days=1), Inspection.submitted_at < start).label("delivered"),
        ).select_from(InspectionRequest).join(Quote, Quote.id == InspectionRequest.quote_id).outerjoin(Booking, Booking.request_id == InspectionRequest.id)
            .outerjoin(Inspection, Inspection.booking_id == Booking.id).where(InspectionRequest.company_id == row.company_id))).one()
        unread = (await company_alerts(db, row.company_id, row.user_id)).unread
        body = (f"Buenos días.\n\nEsto es lo que tiene {name} hoy:\n\n- Citas de hoy: {counts.today}\n- Solicitudes por asignar: {counts.waiting}\n"
                f"- Informes entregados ayer: {counts.delivered}\n- Avisos sin leer: {unread}\n\nAbre CHEQUEAO para ver los detalles. "
                "Puedes apagar este resumen en Avisos, Elegir avisos.")
        enqueue(db, email, f"Tu día en CHEQUEAO: {counts.today} {'cita' if counts.today == 1 else 'citas'}", body, timestamp + timedelta(hours=6))
        row.last_email_on = today
