from datetime import timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.auth.repositories.authentication import audit
from app.modules.availability.services.availability import require_professional
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.calendar.repositories.calendar_block import release_expired
from app.modules.calendar.schemas.calendar_block import CalendarBlockInput


async def add_absence(db: AsyncSession, evaluator_id: UUID, data: CalendarBlockInput) -> CalendarBlock:
    await require_professional(db, evaluator_id, lock=True)
    timestamp = now()
    if data.starts_at < timestamp or data.ends_at > timestamp + timedelta(days=366):
        raise HTTPException(422, detail={"code": "INVALID_CALENDAR_INTERVAL"})
    await release_expired(db, evaluator_id)
    block = CalendarBlock(evaluator_id=evaluator_id, source="manual", status="confirmed", **data.model_dump())
    db.add(block)
    try:
        await db.flush()
    except IntegrityError as error:
        if getattr(error.orig, "sqlstate", None) == "23P01":
            raise HTTPException(409, detail={"code": "CALENDAR_OVERLAP"}) from None
        raise
    audit(db, "calendar_absence_created", evaluator_id, block.id)
    return block


async def cancel_absence(db: AsyncSession, evaluator_id: UUID, block_id: UUID) -> None:
    block = await db.get(CalendarBlock, block_id, with_for_update=True)
    if not block or block.evaluator_id != evaluator_id or block.source != "manual":
        raise HTTPException(404, detail={"code": "CALENDAR_BLOCK_NOT_FOUND"})
    if block.status != "cancelled":
        block.status = "cancelled"
        audit(db, "calendar_absence_cancelled", evaluator_id, block.id)
