from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy import select

from app.api.dependencies import Database
from app.core.security import now
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.catalog.routers.service_type import PageLimit
from app.modules.dispatch.models.invitation import DispatchInvitation
from app.modules.dispatch.schemas.invitation import InvitationView
from app.modules.dispatch.services.invitation import (
    decline_invitation,
    invitation_view,
    preview_invitation,
)
from app.modules.pricing.schemas.rate import QuoteView
from app.modules.providers.services.provider import require_independent
from app.modules.requests.models.independent import IndependentRequest
from app.modules.requests.models.inspection_request import InspectionRequest

router = APIRouter(tags=["dispatch invitations"], dependencies=[Depends(auth_ip_budget)])


@router.get("/me/dispatch-invitations", response_model=list[InvitationView])
async def list_invitations(db: Database, identity: CurrentUser, after: UUID | None = None, limit: PageLimit = 30):
    await require_independent(db, identity.user.id)
    timestamp = now()
    query = (
        select(DispatchInvitation, IndependentRequest)
        .join(IndependentRequest, IndependentRequest.request_id == DispatchInvitation.request_id)
        .join(InspectionRequest, InspectionRequest.id == IndependentRequest.request_id)
        .where(DispatchInvitation.evaluator_id == identity.user.id, DispatchInvitation.status == "pending",
               DispatchInvitation.expires_at > timestamp, InspectionRequest.status == "collecting",
               IndependentRequest.closes_at > timestamp)
    )
    if after is not None:
        query = query.where(DispatchInvitation.id > after)
    rows = await db.execute(query.order_by(DispatchInvitation.id).limit(limit))
    return [invitation_view(*row) for row in rows]


@router.post("/dispatch-invitations/{invitation_id}/preview", response_model=QuoteView)
async def preview_proposal(invitation_id: UUID, db: Database, identity: CurrentUser):
    await require_independent(db, identity.user.id)
    return await preview_invitation(db, invitation_id, identity.user.id)


@router.post("/dispatch-invitations/{invitation_id}/decline", status_code=204)
async def decline_dispatch_invitation(invitation_id: UUID, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    await require_independent(db, actor.id)
    await decline_invitation(db, invitation_id, actor.id)
