from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import exists, select

from app.api.dependencies import Database
from app.modules.auth.repositories.authentication import audit
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.catalog.models.service_type import ServiceType
from app.modules.centers.models.center import Center, CenterService
from app.modules.centers.schemas.center import CenterInput, CenterView, PublicCenterDirections
from app.modules.centers.services.center import center_views, save_center
from app.modules.providers.services.provider import get_public_provider, manage_provider

router = APIRouter(prefix="/providers/{provider_id}", tags=["centers"], dependencies=[Depends(auth_ip_budget)])
PageLimit = Annotated[int, Query(ge=1, le=100)]


async def page(db: Database, provider_id: UUID, after: UUID | None, limit: int, *, public: bool):
    query = select(Center).where(Center.provider_id == provider_id)
    if public:
        has_service = exists(select(CenterService.center_id).join(ServiceType).where(
            CenterService.center_id == Center.id, ServiceType.active.is_(True),
        ))
        query = query.where(Center.active.is_(True), has_service)
    if after:
        query = query.where(Center.id > after)
    rows = (await db.scalars(query.order_by(Center.id).limit(limit))).all()
    return await center_views(db, list(rows), public=public)


@router.get("/centers", response_model=list[CenterView])
async def list_centers(provider_id: UUID, db: Database, after: UUID | None = None, limit: PageLimit = 30):
    await get_public_provider(db, provider_id)
    return await page(db, provider_id, after, limit, public=True)


@router.get("/management/centers", response_model=list[CenterView])
async def manage_centers(
    provider_id: UUID, db: Database, identity: CurrentUser, after: UUID | None = None, limit: PageLimit = 30,
):
    await manage_provider(db, provider_id, identity.user.id)
    return await page(db, provider_id, after, limit, public=False)


@router.post("/centers", status_code=201, response_model=CenterView)
async def add_center(provider_id: UUID, data: CenterInput, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    await manage_provider(db, provider_id, actor.id, lock=True)
    return await save_center(db, provider_id, data, actor.id)


@router.put("/centers/{center_id}", response_model=CenterView)
async def replace_center(provider_id: UUID, center_id: UUID, data: CenterInput, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    await manage_provider(db, provider_id, actor.id, lock=True)
    return await save_center(db, provider_id, data, actor.id, center_id)


@router.patch("/centers/{center_id}/public-directions", response_model=PublicCenterDirections)
async def update_public_directions(
    provider_id: UUID, center_id: UUID, data: PublicCenterDirections, db: Database, identity: CurrentUser,
):
    actor = await confirm_current_session(db, identity)
    await manage_provider(db, provider_id, actor.id, lock=True)
    row = await db.scalar(select(Center).where(Center.id == center_id, Center.provider_id == provider_id).with_for_update())
    if row is None:
        raise HTTPException(404, detail={"code": "CENTER_NOT_FOUND"})
    row.public_entrance_instructions = data.public_entrance_instructions
    audit(db, "center_public_directions_updated", actor.id, center_id)
    return data
