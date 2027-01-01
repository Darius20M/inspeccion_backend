"""Ingresos del mes de la empresa y la descarga para su contabilidad."""
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.bookings.models.booking import Booking
from app.modules.companies.schemas.workspace import CompanyReport, MonthIncome, ReportLine, ReportPerson
from app.modules.companies.services.payouts import count_withdrawals
from app.modules.inspections.models.rating import InspectionRating
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.repositories.company_payments import payments_between, provider_income, provider_market
from app.modules.requests.schemas.inspection_request import CompanyPayment

MONTHS_SHOWN = 6


def shift_month(month: date, months: int) -> date:
    index = month.year * 12 + month.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)


def day_start(day: date, zone: ZoneInfo) -> datetime:
    return datetime.combine(day, time.min, zone)


def grouped(payments: list[CompanyPayment], key) -> list[ReportLine]:
    groups: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for payment in payments:
        group = groups[key(payment)]
        group[0] += payment.kind == "evaluation"
        group[1] += payment.amount_minor
    return sorted((ReportLine(name=name, evaluations=count, amount_minor=amount) for name, (count, amount) in groups.items()),
                  key=lambda line: -line.amount_minor)


async def monthly_income(db: AsyncSession, provider_id: UUID, currency: str, first: date, zone: ZoneInfo) -> list[MonthIncome]:
    income = provider_income(provider_id, currency)
    month = func.to_char(func.timezone(zone.key, income.c.created_at), "YYYY-MM").label("month")
    end = day_start(shift_month(first, MONTHS_SHOWN), zone)
    rows = dict((await db.execute(select(month, func.sum(income.c.amount)).where(
        income.c.created_at >= day_start(first, zone), income.c.created_at < end).group_by("month"))).tuples().all())
    keys = [shift_month(first, index).strftime("%Y-%m") for index in range(MONTHS_SHOWN)]
    return [MonthIncome(month=key, amount_minor=int(rows.get(key, 0))) for key in keys]


async def company_report(db: AsyncSession, company_id: UUID, month: date | None) -> CompanyReport:
    provider_id, timezone, currency = await provider_market(db, company_id)
    zone = ZoneInfo(timezone)
    month = (month or now().astimezone(zone).date()).replace(day=1)
    first = shift_month(month, 1 - MONTHS_SHOWN)
    start, end = day_start(month, zone), day_start(shift_month(month, 1), zone)
    report = CompanyReport(month=month.strftime("%Y-%m"), timezone=timezone, currency=currency, has_earlier=False, evaluations=0,
                           amount_minor=0, average_rating=None, withdrawals=0, months=[], people=[], vehicles=[], places=[])
    if provider_id is None:
        report.months = [MonthIncome(month=shift_month(first, index).strftime("%Y-%m"), amount_minor=0) for index in range(MONTHS_SHOWN)]
        return report
    payments = await payments_between(db, provider_id, currency, start, end)
    income = provider_income(provider_id, currency)
    report.has_earlier = bool(await db.scalar(select(select(income.c.checkout_id).where(income.c.created_at < start).exists())))
    report.months = await monthly_income(db, provider_id, currency, first, zone)
    report.evaluations = sum(payment.kind == "evaluation" for payment in payments)
    report.amount_minor = sum(payment.amount_minor for payment in payments)
    report.withdrawals = await count_withdrawals(db, provider_id, currency, start, end)

    ratings = dict((await db.execute(
        select(InspectionRating.evaluator_id, func.array_agg(InspectionRating.stars))
        .join(Booking, Booking.id == InspectionRating.booking_id).join(InspectionRequest, InspectionRequest.id == Booking.request_id)
        .where(InspectionRequest.company_id == company_id, InspectionRating.created_at >= start, InspectionRating.created_at < end)
        .group_by(InspectionRating.evaluator_id))).tuples().all())
    everyone = [stars for person in ratings.values() for stars in person]
    report.average_rating = sum(everyone) / len(everyone) if everyone else None
    people: dict[UUID, ReportPerson] = {}
    for payment in payments:
        if payment.evaluator is None:
            continue
        stars = ratings.get(payment.evaluator.id)
        person = people.setdefault(payment.evaluator.id, ReportPerson(
            id=payment.evaluator.id, name=payment.evaluator.full_name, evaluations=0, amount_minor=0,
            average_rating=sum(stars) / len(stars) if stars else None))
        person.evaluations += payment.kind == "evaluation"
        person.amount_minor += payment.amount_minor
    report.people = sorted(people.values(), key=lambda person: -person.amount_minor)
    report.vehicles = grouped(payments, lambda payment: payment.vehicle_class or "Otro")
    report.places = grouped(payments, lambda payment: payment.modality or "home")
    return report


def period(start: date, end: date, timezone: str) -> tuple[datetime, datetime]:
    zone = ZoneInfo(timezone)
    return day_start(start, zone), day_start(end + timedelta(days=1), zone)
