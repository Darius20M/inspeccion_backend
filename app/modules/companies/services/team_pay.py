"""Lo que le toca a cada evaluador de la empresa y lo que ya se le pagó."""
from bisect import bisect_right
from collections import defaultdict
from datetime import date, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.auth.repositories.authentication import audit
from app.modules.companies.models.team_pay import TeamPayment, TeamPayTerms
from app.modules.companies.schemas.team_pay import PayInput, PayLine, PayRecord, PayTerms, TeamPay, TeamPayPerson
from app.modules.companies.services.company import company_access
from app.modules.companies.services.reports import day_start, shift_month
from app.modules.memberships.models.membership import CompanyMembership
from app.modules.requests.repositories.company_payments import payments_between, provider_income, provider_market
from app.modules.requests.schemas.inspection_request import CompanyPayment
from app.modules.rewards.models.reward import InspectionTip
from app.modules.users.models.user import User


def conflict(code: str) -> HTTPException:
    return HTTPException(409, detail={"code": code})


def terms_at(history: list[TeamPayTerms], at: datetime) -> TeamPayTerms | None:
    """Those in force at that moment. The first ones also cover what came before them."""
    return history[max(0, bisect_right(history, at, key=lambda row: row.created_at) - 1)] if history else None


def share(payment: CompanyPayment, history: list[TeamPayTerms]) -> int:
    """With the terms of the day it was charged, so a refund undoes what was agreed then."""
    terms = terms_at(history, payment.charged_at or payment.paid_at)
    if terms is None or terms.kind == "salary" or (payment.was_cancelled and (terms.kind == "visit" or not terms.cancellations)):
        return 0
    if terms.kind == "percent":
        # Rounded on the absolute value, so a refund takes back exactly what was added.
        part = (abs(payment.amount_minor) * terms.percent + 50) // 100
        return part if payment.amount_minor >= 0 else -part
    return -terms.amount_minor if payment.kind == "refund" else terms.amount_minor


def salary(history: list[TeamPayTerms], start: datetime, end: datetime) -> int:
    """A month counts when the salary was agreed before it ended."""
    last = min(end, now())
    terms = terms_at(history, last) if history and history[0].created_at < end and start <= now() else None
    return terms.amount_minor if terms and terms.kind == "salary" else 0


async def terms_by_person(db: AsyncSession, company_id: UUID) -> dict[UUID, list[TeamPayTerms]]:
    history: dict[UUID, list[TeamPayTerms]] = defaultdict(list)
    for row in await db.scalars(select(TeamPayTerms).where(TeamPayTerms.company_id == company_id).order_by(TeamPayTerms.created_at, TeamPayTerms.id)):
        history[row.evaluator_id].append(row)
    return history


async def team_pay(db: AsyncSession, company_id: UUID, month: date | None) -> TeamPay:
    provider_id, timezone, currency = await provider_market(db, company_id)
    zone = ZoneInfo(timezone)
    month = (month or now().astimezone(zone).date()).replace(day=1)
    start, end = day_start(month, zone), day_start(shift_month(month, 1), zone)
    lines = await payments_between(db, provider_id, currency, start, end) if provider_id else []
    history = await terms_by_person(db, company_id)
    tips = dict((await db.execute(
        select(InspectionTip.evaluator_id, func.sum(InspectionTip.amount_minor)).where(
            InspectionTip.company_id == company_id, InspectionTip.currency == currency, InspectionTip.refunded_at.is_(None),
            InspectionTip.created_at >= start, InspectionTip.created_at < end).group_by(InspectionTip.evaluator_id))).tuples().all())
    records: dict[UUID, list[TeamPayment]] = defaultdict(list)
    for row in await db.scalars(select(TeamPayment).where(TeamPayment.company_id == company_id, TeamPayment.month == month, TeamPayment.currency == currency)
                                .order_by(TeamPayment.paid_at, TeamPayment.id)):
        records[row.evaluator_id].append(row)
    involved = {*records, *tips, *(line.evaluator.id for line in lines if line.evaluator)}
    people = (await db.execute(
        select(User.id, User.full_name).outerjoin(CompanyMembership, (CompanyMembership.user_id == User.id) & (CompanyMembership.company_id == company_id))
        .where(User.id.in_(involved) | ((CompanyMembership.role == "EVALUATOR") & CompanyMembership.active.is_(True)))
        .order_by(User.full_name, User.id))).all()
    result = []
    for person in people:
        own = [line for line in lines if line.evaluator and line.evaluator.id == person.id]
        agreed = history.get(person.id, [])
        shown = [PayLine(id=line.id, kind=line.kind, at=line.paid_at, vehicle_description=line.vehicle_description, vehicle_photo_url=line.vehicle_photo_url,
                         charged_minor=line.amount_minor, share_minor=share(line, agreed)) for line in own]
        result.append(TeamPayPerson(
            id=person.id, name=person.full_name, terms=PayTerms.model_validate(agreed[-1], from_attributes=True) if agreed else None,
            evaluations=sum(line.kind == "evaluation" for line in own), charged_minor=sum(line.amount_minor for line in own),
            share_minor=sum(line.share_minor for line in shown) + salary(agreed, start, end), tips_minor=int(tips.get(person.id, 0)),
            paid_minor=sum(row.amount_minor for row in records[person.id]), lines=shown,
            payments=[PayRecord.model_validate(row, from_attributes=True) for row in records[person.id]]))
    result.sort(key=lambda row: -(row.share_minor + row.tips_minor))
    income = provider_income(provider_id, currency) if provider_id else None
    return TeamPay(month=month.strftime("%Y-%m"), timezone=timezone, currency=currency, people=result, income_minor=sum(line.amount_minor for line in lines),
                   has_earlier=income is not None and bool(await db.scalar(select(select(income.c.checkout_id).where(income.c.created_at < start).exists()))))


async def require_evaluator(db: AsyncSession, company_id: UUID, evaluator_id: UUID) -> None:
    member = await db.get(CompanyMembership, (company_id, evaluator_id))
    if member is None or member.role != "EVALUATOR":
        raise HTTPException(404, detail={"code": "MEMBERSHIP_NOT_FOUND"})


async def save_terms(db: AsyncSession, company_id: UUID, evaluator_id: UUID, actor_id: UUID, data: PayTerms) -> None:
    await company_access(db, company_id, actor_id, permission="team_pay", lock=True)
    await require_evaluator(db, company_id, evaluator_id)
    history = (await terms_by_person(db, company_id)).get(evaluator_id, [])
    if history and PayTerms.model_validate(history[-1], from_attributes=True) == data:
        return
    db.add(TeamPayTerms(company_id=company_id, evaluator_id=evaluator_id, created_at=now(), created_by=actor_id, **data.model_dump()))
    await db.flush()
    audit(db, "company_team_pay_terms_saved", actor_id, evaluator_id)


async def record_payment(db: AsyncSession, company_id: UUID, evaluator_id: UUID, actor_id: UUID, data: PayInput) -> None:
    # The lock on the company makes two people paying at once wait for each other.
    await company_access(db, company_id, actor_id, permission="team_pay", lock=True)
    prior = await db.get(TeamPayment, data.id)
    if prior is not None:
        if (prior.company_id, prior.evaluator_id, prior.month) != (company_id, evaluator_id, data.month.replace(day=1)):
            raise conflict("TEAM_PAYMENT_CONFLICT")
        return
    pay = await team_pay(db, company_id, data.month)
    person = next((row for row in pay.people if row.id == evaluator_id), None)
    if person is None:
        raise HTTPException(404, detail={"code": "MEMBERSHIP_NOT_FOUND"})
    if person.share_minor + person.tips_minor - person.paid_minor != data.expected_minor:
        raise conflict("TEAM_PAYMENT_CHANGED")
    db.add(TeamPayment(id=data.id, company_id=company_id, evaluator_id=evaluator_id, month=data.month.replace(day=1), amount_minor=data.expected_minor,
                       currency=pay.currency, method=data.method, paid_at=now(), paid_by=actor_id))
    await db.flush()
    audit(db, "company_team_payment_recorded", actor_id, data.id)


async def remove_payment(db: AsyncSession, company_id: UUID, payment_id: UUID, actor_id: UUID) -> None:
    await company_access(db, company_id, actor_id, permission="team_pay", lock=True)
    row = await db.get(TeamPayment, payment_id)
    if row is None or row.company_id != company_id:
        return
    await db.delete(row)
    audit(db, "company_team_payment_removed", actor_id, payment_id)
