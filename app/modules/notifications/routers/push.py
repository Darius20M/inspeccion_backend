from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert

from app.api.dependencies import Database
from app.core.config import get_settings
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.notifications.models.push import PushDevice
from app.modules.evaluators.models.evaluator import EvaluatorProfile

router = APIRouter(prefix="/me/push-devices", tags=["push"], dependencies=[Depends(auth_ip_budget)])


class PushRegistration(BaseModel):
    token: str = Field(max_length=255, pattern=r"^(Expo|Exponent)PushToken\[[A-Za-z0-9_\-]+\]$")


async def enabled_for(db: Database, identity: CurrentUser) -> bool:
    settings = get_settings()
    if not settings.expo_push_enabled or not settings.expo_push_evaluator_only:
        return settings.expo_push_enabled
    profile = await db.get(EvaluatorProfile, identity.user.id)
    return profile is not None and profile.status == "approved"


@router.get("/availability")
async def push_availability(db: Database, identity: CurrentUser):
    return {"available": await enabled_for(db, identity)}


@router.put("/{installation_id}", status_code=204)
async def register_push(installation_id: UUID, data: PushRegistration, db: Database, identity: CurrentUser):
    if get_settings().expo_push_evaluator_only and not await enabled_for(db, identity):
        raise HTTPException(403, detail={"code": "APPROVED_EVALUATOR_REQUIRED"})
    actor = await confirm_current_session(db, identity)
    await db.execute(delete(PushDevice).where(
        PushDevice.installation_id == installation_id, PushDevice.token != data.token,
    ))
    values = {"installation_id": installation_id, "user_id": actor.id, "session_id": identity.session.id}
    await db.execute(insert(PushDevice).values(token=data.token, **values).on_conflict_do_update(
        index_elements=[PushDevice.token], set_=values,
    ))
    return Response(status_code=204)


@router.delete("/{installation_id}", status_code=204)
async def unregister_push(installation_id: UUID, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    await db.execute(delete(PushDevice).where(PushDevice.installation_id == installation_id, PushDevice.user_id == actor.id))
    return Response(status_code=204)
