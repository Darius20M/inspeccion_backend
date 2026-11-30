from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.dialects.postgresql import insert

from app.api.dependencies import Database
from app.modules.auth.repositories.authentication import audit
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.eligibility.models.coverage import HomeCoverage
from app.modules.eligibility.schemas.coverage import CoverageInput
from app.modules.providers.services.provider import manage_provider

router = APIRouter(prefix="/providers/{provider_id}/coverage", tags=["coverage"], dependencies=[Depends(auth_ip_budget)])


@router.get("", response_model=CoverageInput)
async def read_coverage(provider_id: UUID, db: Database, identity: CurrentUser):
    await manage_provider(db, provider_id, identity.user.id)
    row = await db.get(HomeCoverage, provider_id)
    if row is None:
        raise HTTPException(404, detail={"code": "COVERAGE_NOT_CONFIGURED"})
    return row


@router.put("", response_model=CoverageInput)
async def update_coverage(provider_id: UUID, data: CoverageInput, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    await manage_provider(db, provider_id, actor.id, lock=True)
    values = data.model_dump()
    query = insert(HomeCoverage).values(provider_id=provider_id, **values)
    await db.execute(query.on_conflict_do_update(index_elements=[HomeCoverage.provider_id], set_=values))
    audit(db, "home_coverage_updated", actor.id, provider_id)
    return data


@router.delete("", status_code=204)
async def remove_coverage(provider_id: UUID, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    await manage_provider(db, provider_id, actor.id, lock=True)
    row = await db.get(HomeCoverage, provider_id)
    if row:
        await db.delete(row)
        audit(db, "home_coverage_removed", actor.id, provider_id)
