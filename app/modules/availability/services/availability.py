from datetime import datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import and_, exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.repositories.authentication import audit
from app.modules.availability.models.availability import Availability
from app.modules.availability.schemas.availability import AvailabilityInput
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.calendar.repositories.calendar_block import overlapping_blocks
from app.modules.companies.services.company import company_access
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.memberships.models.membership import CompanyMembership
from app.modules.providers.models.provider import Provider
from app.modules.providers.services.provider import require_independent
from app.modules.users.models.user import User


def fits_day(hours: list[dict], weekday: int, begin: timedelta, finish: timedelta) -> bool:
    return any(window["weekday"] == weekday and timedelta(minutes=window["start_minute"]) <= begin
               and finish < timedelta(minutes=window["end_minute"]) for window in hours)


def fits_weekly_hours(
    hours: list[dict], starts_at: datetime, ends_at: datetime, timezone: str,
) -> bool:
    """Whether one person's week covers the whole visit. Hours that meet at midnight count as continuous."""
    zone = ZoneInfo(timezone)
    local_start = starts_at.astimezone(zone)
    last_instant = (ends_at - timedelta(microseconds=1)).astimezone(zone)
    if local_start.utcoffset() != last_instant.utcoffset():
        return False
    midnight = local_start.replace(hour=0, minute=0, second=0, microsecond=0)
    begin, finish, day = local_start - midnight, last_instant - midnight, timedelta(days=1)
    weekday = local_start.weekday()
    while finish >= day:
        if not fits_day(hours, weekday, begin, day - timedelta(microseconds=1)):
            return False
        begin, finish, weekday = timedelta(), finish - day, (weekday + 1) % 7
    return fits_day(hours, weekday, begin, finish)


async def require_professional(db: AsyncSession, evaluator_id: UUID, *, lock: bool = False) -> None:
    profile = await db.get(EvaluatorProfile, evaluator_id, with_for_update=lock, populate_existing=lock)
    if not profile or profile.status != "approved":
        raise HTTPException(403, detail={"code": "APPROVED_EVALUATOR_REQUIRED"})


async def read_availability(db: AsyncSession, evaluator_id: UUID, company_id: UUID | None) -> Availability | None:
    if company_id is None:
        await require_independent(db, evaluator_id)
    else:
        company, membership = await company_access(db, company_id, evaluator_id)
        if membership.role != "EVALUATOR" or company.status != "approved":
            raise HTTPException(403, detail={"code": "COMPANY_EVALUATOR_REQUIRED"})
        await require_professional(db, evaluator_id)
    return await db.scalar(select(Availability).where(
        Availability.evaluator_id == evaluator_id, Availability.company_id == company_id,
    ))


async def update_availability(db: AsyncSession, evaluator_id: UUID, data: AvailabilityInput) -> None:
    await require_professional(db, evaluator_id, lock=True)
    row = await read_availability(db, evaluator_id, data.company_id)
    hours = data.model_dump(mode="json")["hours"]
    if row is None:
        db.add(Availability(evaluator_id=evaluator_id, company_id=data.company_id, hours=hours))
    else:
        row.hours = hours
    audit(db, "availability_updated", evaluator_id, data.company_id)


def eligible_evaluator_schedules(provider: Provider, *, capabilities: list[str] | None = None):
    query = select(Availability.hours).join(User, User.id == Availability.evaluator_id).where(
        Availability.company_id == provider.company_id,
        User.active.is_(True), User.email_verified_at.is_not(None),
    )
    if provider.company_id:
        query = (
            query.join(CompanyMembership, and_(CompanyMembership.user_id == Availability.evaluator_id,
                                              CompanyMembership.company_id == provider.company_id))
            .join(EvaluatorProfile, EvaluatorProfile.user_id == Availability.evaluator_id)
            .where(CompanyMembership.active.is_(True), CompanyMembership.role == "EVALUATOR",
                   EvaluatorProfile.status == "approved")
        )
    else:
        query = query.where(Availability.evaluator_id == provider.evaluator_id)
    if capabilities:
        qualified = exists(select(EvaluatorProfile.user_id).where(
            EvaluatorProfile.user_id == Availability.evaluator_id,
            EvaluatorProfile.capabilities.contains(capabilities),
        ).correlate(Availability))
        query = query.where(qualified)
    return query


def free_evaluator_schedules(
    provider: Provider, starts_at: datetime, ends_at: datetime, *, capabilities: list[str] | None = None,
):
    busy = exists(select(CalendarBlock.id).where(
        CalendarBlock.evaluator_id == Availability.evaluator_id, *overlapping_blocks(starts_at, ends_at),
    ))
    return eligible_evaluator_schedules(provider, capabilities=capabilities).where(~busy)


def free_independent_evaluator(
    provider: Provider, starts_at: datetime, ends_at: datetime, *, capabilities: list[str] | None = None,
):
    busy = exists(select(CalendarBlock.id).where(
        CalendarBlock.evaluator_id == provider.evaluator_id, *overlapping_blocks(starts_at, ends_at),
    ))
    query = select(User.id, User.full_name).join(EvaluatorProfile, EvaluatorProfile.user_id == User.id).where(
        User.id == provider.evaluator_id, User.active.is_(True), User.email_verified_at.is_not(None),
        EvaluatorProfile.status == "approved", ~busy,
    )
    return query.where(EvaluatorProfile.capabilities.contains(capabilities)) if capabilities else query


async def evaluator_is_available(
    db: AsyncSession, provider: Provider, starts_at: datetime, ends_at: datetime, timezone: str,
) -> bool:
    if provider.evaluator_id is not None and provider.accept_any_request:
        return await db.scalar(free_independent_evaluator(provider, starts_at, ends_at)) is not None
    query = free_evaluator_schedules(provider, starts_at, ends_at)
    return any(fits_weekly_hours(hours, starts_at, ends_at, timezone) for hours in (await db.scalars(query)).all())
