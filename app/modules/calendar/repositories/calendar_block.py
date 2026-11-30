from collections.abc import Iterable
from datetime import datetime
from uuid import UUID

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.calendar.models.calendar_block import ACTIVE_BLOCKS, CalendarBlock


def overlapping_blocks(starts_at: datetime, ends_at: datetime):
    return (
        CalendarBlock.starts_at < ends_at,
        CalendarBlock.ends_at > starts_at,
        CalendarBlock.status.in_(ACTIVE_BLOCKS),
        or_(CalendarBlock.status != "held", CalendarBlock.expires_at > now()),
    )


async def center_has_capacity(
    db: AsyncSession, center_id: UUID, capacity: int, starts_at: datetime, ends_at: datetime,
) -> bool:
    query = select(CalendarBlock.starts_at, CalendarBlock.ends_at).where(
        CalendarBlock.center_id == center_id, *overlapping_blocks(starts_at, ends_at),
    )
    slots = [(left, right) for left, right in await db.execute(query)]
    return fits_center_capacity(slots, capacity, starts_at, ends_at)


def fits_center_capacity(
    slots: Iterable[tuple[datetime, datetime]], capacity: int, starts_at: datetime, ends_at: datetime,
) -> bool:
    slots = [(left, right) for left, right in slots if left < ends_at and right > starts_at]
    events = [(max(left, starts_at), 1) for left, _ in slots]
    events.extend((min(right, ends_at), -1) for _, right in slots)
    concurrent = 0
    for _, change in sorted(events):
        concurrent += change
        if concurrent >= capacity:
            return False
    return True


async def release_expired(db: AsyncSession, evaluator_id: UUID) -> None:
    await db.execute(update(CalendarBlock).where(
        CalendarBlock.evaluator_id == evaluator_id,
        CalendarBlock.status == "held", CalendarBlock.expires_at <= now(),
    ).values(status="cancelled"))
