from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy import select

from app.api.dependencies import Database
from app.core.security import now
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.calendar.models.calendar_block import ACTIVE_BLOCKS, CalendarBlock
from app.modules.calendar.schemas.calendar_block import (
    CalendarBlockInput,
    CalendarBlockView,
)
from app.modules.calendar.services.calendar_block import add_absence, cancel_absence

router = APIRouter(tags=["calendar"], dependencies=[Depends(auth_ip_budget)])


@router.get("/me/calendar", response_model=list[CalendarBlockView])
async def calendar(db: Database, identity: CurrentUser):
    query = select(CalendarBlock).where(
        CalendarBlock.evaluator_id == identity.user.id, CalendarBlock.status.in_(ACTIVE_BLOCKS),
        CalendarBlock.ends_at > now(),
    ).order_by(CalendarBlock.starts_at).limit(100)
    return (await db.scalars(query)).all()


@router.post("/me/calendar-blocks", status_code=201, response_model=CalendarBlockView)
async def add_block(data: CalendarBlockInput, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    return await add_absence(db, user.id, data)


@router.delete("/me/calendar-blocks/{block_id}", status_code=204)
async def delete_block(block_id: UUID, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    await cancel_absence(db, user.id, block_id)
