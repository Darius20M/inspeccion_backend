from uuid import UUID

from fastapi import APIRouter, Depends

from app.api.dependencies import Database
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.availability.schemas.availability import AvailabilityInput
from app.modules.availability.services.availability import (
    read_availability,
    update_availability,
)

router = APIRouter(prefix="/me/availability", tags=["availability"], dependencies=[Depends(auth_ip_budget)])


@router.get("", response_model=AvailabilityInput)
async def availability(db: Database, identity: CurrentUser, company_id: UUID | None = None):
    row = await read_availability(db, identity.user.id, company_id)
    return {"company_id": company_id, "hours": row.hours if row else []}


@router.put("", response_model=AvailabilityInput)
async def save_availability(data: AvailabilityInput, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    await update_availability(db, user.id, data)
    return data
