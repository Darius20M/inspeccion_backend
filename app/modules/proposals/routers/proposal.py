from uuid import UUID

from fastapi import APIRouter, Depends, Response

from app.api.dependencies import Database
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.bookings.schemas.booking import BookingView
from app.modules.proposals.schemas.proposal import ProposalView, SubmitProposal
from app.modules.proposals.services.proposal import (
    discard_proposal,
    request_proposals,
    select_proposal,
    submit_proposal,
)
from app.modules.providers.services.provider import require_independent

router = APIRouter(tags=["proposals"], dependencies=[Depends(auth_ip_budget)])
REQUEST_PROPOSALS = "/independent-requests/{request_id}/proposals"


@router.post("/dispatch-invitations/{invitation_id}/proposals", status_code=201, response_model=ProposalView)
async def send_proposal(
    invitation_id: UUID, data: SubmitProposal, response: Response, db: Database, identity: CurrentUser,
):
    actor = await confirm_current_session(db, identity)
    await require_independent(db, actor.id)
    result, created = await submit_proposal(db, invitation_id, actor.id, data.quote_id)
    if not created:
        response.status_code = 200
    return result


@router.get(REQUEST_PROPOSALS, response_model=list[ProposalView])
async def list_proposals(request_id: UUID, db: Database, identity: CurrentUser, include_history: bool = False):
    return await request_proposals(db, identity.user.id, request_id, include_history)


@router.post(REQUEST_PROPOSALS + "/{proposal_id}/discard", response_model=ProposalView)
async def discard_independent_proposal(request_id: UUID, proposal_id: UUID, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    return await discard_proposal(db, request_id, proposal_id, actor.id)


@router.post(REQUEST_PROPOSALS + "/{proposal_id}/select", status_code=201, response_model=BookingView)
async def select_independent_proposal(
    request_id: UUID, proposal_id: UUID, response: Response, db: Database, identity: CurrentUser,
):
    actor = await confirm_current_session(db, identity)
    result, created = await select_proposal(db, request_id, proposal_id, actor.id)
    if not created:
        response.status_code = 200
    return result
