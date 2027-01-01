from datetime import date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import func, literal, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.security import now
from app.modules.bookings.models.booking import Booking
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.catalog.models.service_type import ServiceType, VehicleClass
from app.modules.checkout.models.checkout import Checkout, CheckoutOffer, CheckoutPolicy, CheckoutQuote
from app.modules.checkout.repositories.activity_vehicles import checkout_vehicle
from app.modules.ledger.models.entry import PaymentEntry
from app.modules.markets.models.market import Market
from app.modules.payments.models.payment import ManualTestSettlement, Payment
from app.modules.providers.models.provider import Provider
from app.modules.requests.schemas.inspection_request import CompanyPayment, CompanyPayments
from app.modules.users.models.user import User
from app.modules.vehicles.models.vehicle import VehicleModel
from app.modules.vehicles.services.catalog_photos import photo_url

DEFAULT_TIMEZONE = "America/Santo_Domingo"
DEFAULT_CURRENCY = "DOP"


async def provider_market(db: AsyncSession, company_id: UUID) -> tuple[UUID | None, str, str]:
    row = (await db.execute(
        select(Provider.id, Market.timezone, Market.currency).join(Market, Market.id == Provider.market_id)
        .where(Provider.company_id == company_id)
    )).one_or_none()
    return (row.id, row.timezone, row.currency) if row else (None, DEFAULT_TIMEZONE, DEFAULT_CURRENCY)


def provider_income(provider_id: UUID, currency: str):
    """Every movement that adds to or takes from what the provider earns, whichever way it was charged."""
    return union_all(
        select(PaymentEntry.checkout_id, PaymentEntry.kind, PaymentEntry.provider_minor.label("amount"), PaymentEntry.created_at)
        .join(Payment, Payment.checkout_id == PaymentEntry.checkout_id)
        .where(Payment.provider_id == provider_id, Payment.currency == currency, PaymentEntry.provider_minor != 0,
               PaymentEntry.kind.in_(("capture", "cancellation_fee", "refund"))),
        select(ManualTestSettlement.checkout_id, literal("capture"), ManualTestSettlement.amount_minor, ManualTestSettlement.created_at)
        .where(ManualTestSettlement.provider_id == provider_id, ManualTestSettlement.currency == currency),
    ).subquery("income")


async def request_income(db: AsyncSession, provider_id: UUID, currency: str, request_ids: list[UUID]) -> dict[UUID, int]:
    """What each request has left the provider so far."""
    income = provider_income(provider_id, currency)
    rows = await db.execute(select(Checkout.request_id, func.sum(income.c.amount)).join(income, income.c.checkout_id == Checkout.id)
                            .where(Checkout.request_id.in_(request_ids)).group_by(Checkout.request_id))
    return {request_id: int(amount) for request_id, amount in rows}


async def company_payments(db: AsyncSession, company_id: UUID, day: date | None) -> CompanyPayments:
    """What the company earned in the week of that day, one line per movement, the latest first."""
    provider_id, timezone, currency = await provider_market(db, company_id)
    zone = ZoneInfo(timezone)
    day = day or now().astimezone(zone).date()
    monday = day - timedelta(days=day.weekday())
    start, end = (datetime.combine(value, time.min, zone) for value in (monday, monday + timedelta(days=7)))
    result = CompanyPayments(timezone=timezone, currency=currency, week_start=monday, has_earlier=False, payments=[])
    if provider_id is None:
        return result
    income = provider_income(provider_id, currency)
    result.payments = await payments_between(db, provider_id, currency, start, end)
    result.has_earlier = bool(await db.scalar(select(select(income.c.checkout_id).where(income.c.created_at < start).exists())))
    return result


async def payments_between(db: AsyncSession, provider_id: UUID, currency: str, start: datetime, end: datetime) -> list[CompanyPayment]:
    """One line per movement of that time, the latest first."""
    income = provider_income(provider_id, currency)
    payments = []
    customer, evaluator = User.__table__.alias("customer"), User.__table__.alias("evaluator")
    charged = aliased(provider_income(provider_id, currency))
    charged_at = select(func.min(charged.c.created_at)).where(
        charged.c.checkout_id == income.c.checkout_id, charged.c.kind != "refund").correlate(income).scalar_subquery()
    rows = await db.execute(
        select(income.c.checkout_id, income.c.kind, income.c.amount, income.c.created_at, charged_at.label("charged_at"), Checkout.request_id,
               Checkout.status, CheckoutQuote.price, CheckoutOffer.details["price"].label("offer_price"),
               ServiceType.name.label("service"), VehicleClass.name.label("vehicle_class"), CheckoutPolicy.modality,
               CheckoutQuote.details["vehicle_description"].as_string().label("vehicle"), VehicleModel.photo_key,
               customer.c.full_name.label("customer"), evaluator.c.id.label("evaluator_id"), evaluator.c.full_name.label("evaluator"))
        .join(Checkout, Checkout.id == income.c.checkout_id).join(CheckoutQuote, CheckoutQuote.id == Checkout.id)
        .join(CheckoutPolicy, CheckoutPolicy.id == CheckoutQuote.policy_id).join(ServiceType, ServiceType.id == CheckoutPolicy.service_type_id)
        .join(VehicleClass, VehicleClass.id == CheckoutPolicy.vehicle_class_id)
        .join(customer, customer.c.id == CheckoutQuote.customer_id)
        .outerjoin(CheckoutOffer, (CheckoutOffer.checkout_id == Checkout.id) & (CheckoutOffer.status == "accepted"))
        .outerjoin(VehicleModel, checkout_vehicle())
        .outerjoin(Booking, Booking.request_id == Checkout.request_id)
        .outerjoin(CalendarBlock, CalendarBlock.id == Booking.calendar_block_id)
        .outerjoin(evaluator, evaluator.c.id == CalendarBlock.evaluator_id)
        .where(income.c.created_at >= start, income.c.created_at < end)
        .order_by(income.c.created_at.desc(), income.c.checkout_id, income.c.kind)
    )
    for row in rows:
        kind = "refund" if row.kind == "refund" else "cancellation" if row.status == "cancelled" else "evaluation"
        parts = {}
        if kind == "evaluation":
            price = row.offer_price or row.price
            base, travel, extras = price["base_minor"], price["travel_minor"], sum(price["extras"].values())
            # Taken from what was really paid, so the lines always add up to it.
            parts = {"base_minor": base, "travel_minor": travel, "extras_minor": extras,
                     "commission_minor": base + travel + extras - row.amount}
        payments.append(CompanyPayment(
            id=f"{row.checkout_id}:{row.kind}", kind=kind, amount_minor=row.amount, paid_at=row.created_at,
            charged_at=row.charged_at, was_cancelled=row.status == "cancelled", request_id=row.request_id,
            customer_name=row.customer, service_name=row.service, vehicle_description=row.vehicle, vehicle_photo_url=photo_url(row.photo_key),
            vehicle_class=row.vehicle_class, modality=row.modality,
            evaluator={"id": row.evaluator_id, "full_name": row.evaluator} if row.evaluator_id else None, **parts,
        ))
    return payments


async def income_by_day(db: AsyncSession, provider_id: UUID, currency: str, week: datetime, timezone: str) -> list[int]:
    """What the company earned each day of the week, Monday first."""
    income = provider_income(provider_id, currency)
    day = func.date(func.timezone(timezone, income.c.created_at)).label("day")
    rows = await db.execute(select(day, func.sum(income.c.amount).label("amount")).where(income.c.created_at >= week).group_by("day"))
    days = [0] * 7
    for row in rows:
        days[(row.day - week.date()).days] += int(row.amount)
    return days
