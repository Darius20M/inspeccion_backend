from datetime import UTC, timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import AuthRejected
from app.core.security import now
from app.modules.auth.repositories.authentication import audit
from app.modules.bookings.schemas.booking import BookingView
from app.modules.bookings.services.booking import (
    booking_view,
    confirm_booking,
    current_provider,
    eligible_evaluators,
    validate_location,
)
from app.modules.checkout.services.policy import current_policy
from app.modules.dispatch.models.invitation import DispatchInvitation
from app.modules.dispatch.services.invitation import (
    close_dispatch,
    expire_dispatch_entries,
    owned_invitation,
    refill_dispatch,
    require_collecting,
    require_pending,
)
from app.modules.pricing.models.rate import ProviderRate, Quote
from app.modules.pricing.services.quote import quote_view
from app.modules.proposals.models.proposal import PROPOSAL_CAPACITY, Proposal
from app.modules.proposals.schemas.proposal import ProposalView
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.repositories.inspection_request import RequestRecord
from app.modules.requests.services.independent import owned_independent
from app.modules.requests.services.inspection_request import read_request

AVAILABILITY_ERRORS = {
    "EVALUATOR_UNAVAILABLE", "OFFER_UNAVAILABLE", "HOME_COVERAGE_UNAVAILABLE",
    "CENTER_UNAVAILABLE", "CENTER_LOCATION_CHANGED", "CENTER_AT_CAPACITY",
}


def proposal_rows():
    return (
        select(Proposal, Quote, ProviderRate).join(Quote, Quote.id == Proposal.quote_id)
        .join(ProviderRate, ProviderRate.id == Quote.rate_id)
    )


def proposal_view(proposal: Proposal, quote: Quote, rate: ProviderRate) -> ProposalView:
    status = proposal.status
    if status == "active" and proposal.expires_at <= now():
        status = "expired"
    return ProposalView(
        id=proposal.id, request_id=proposal.request_id, provider_name=proposal.provider_name, status=status,
        price=quote_view(quote, rate), created_at=proposal.created_at.astimezone(UTC),
        expires_at=proposal.expires_at.astimezone(UTC),
    )


async def request_proposals(db: AsyncSession, customer_id: UUID, request_id: UUID, history: bool) -> list[ProposalView]:
    await owned_independent(db, customer_id, request_id)
    query = proposal_rows().where(Proposal.request_id == request_id)
    if not history:
        query = query.where(Proposal.status == "active", Proposal.expires_at > now())
    return [proposal_view(*row) for row in await db.execute(query.order_by(Proposal.created_at, Proposal.id))]


async def proposal_record(db: AsyncSession, request_id: UUID, proposal_id: UUID):
    query = proposal_rows().where(Proposal.id == proposal_id, Proposal.request_id == request_id)
    row = (await db.execute(query)).one_or_none()
    if row is None:
        raise HTTPException(404, detail={"code": "PROPOSAL_NOT_FOUND"})
    return row


def require_active(proposal: Proposal) -> None:
    if proposal.status != "active" or proposal.expires_at <= now():
        raise HTTPException(409, detail={"code": "PROPOSAL_UNAVAILABLE"})


async def submit_proposal(
    db: AsyncSession, invitation_id: UUID, evaluator_id: UUID, quote_id: UUID,
) -> tuple[ProposalView, bool]:
    invitation, request, details = await owned_invitation(db, invitation_id, evaluator_id, lock=True)
    existing = (await db.execute(proposal_rows().where(Proposal.invitation_id == invitation.id))).one_or_none()
    if existing:
        if existing[0].quote_id != quote_id:
            raise HTTPException(409, detail={"code": "PROPOSAL_ALREADY_SUBMITTED"})
        return proposal_view(*existing), False

    require_pending(invitation, request, details)
    if invitation.preview_quote_id != quote_id:
        raise HTTPException(404, detail={"code": "PROPOSAL_QUOTE_NOT_FOUND"})
    quote = await db.get(Quote, quote_id)
    rate = await db.get(ProviderRate, quote.rate_id)
    if (quote.customer_id != details.customer_id or quote.starts_at != details.starts_at
            or quote.center_id != invitation.center_id or rate.provider_id != invitation.provider_id):
        raise HTTPException(404, detail={"code": "PROPOSAL_QUOTE_NOT_FOUND"})
    if quote.expires_at <= now():
        raise HTTPException(409, detail={"code": "PROPOSAL_QUOTE_EXPIRED"})

    record = RequestRecord(request, quote, rate, None, None)
    provider, market = await current_provider(db, record)
    if provider.evaluator_id != evaluator_id:
        raise HTTPException(404, detail={"code": "INVITATION_NOT_FOUND"})
    await validate_location(db, record, provider, market)
    if not await eligible_evaluators(db, record, provider, market, evaluator_id):
        raise HTTPException(409, detail={"code": "EVALUATOR_UNAVAILABLE"})

    timestamp = now()
    require_pending(invitation, request, details)
    await expire_dispatch_entries(db, request.id, timestamp)
    occupied = set((await db.scalars(select(Proposal.slot).where(
        Proposal.request_id == request.id, Proposal.status == "active",
    ))).all())
    slot = next((value for value in range(1, PROPOSAL_CAPACITY + 1) if value not in occupied), None)
    if slot is None:
        raise HTTPException(409, detail={"code": "PROPOSAL_CAPACITY_REACHED"})
    expires = min(details.closes_at, quote.expires_at, timestamp + timedelta(minutes=get_settings().proposal_ttl_minutes))
    if expires <= timestamp:
        raise HTTPException(409, detail={"code": "PROPOSAL_QUOTE_EXPIRED"})
    proposal = Proposal(request_id=request.id, invitation_id=invitation.id, provider_id=provider.id, quote_id=quote.id,
                        provider_name=provider.display_name, slot=slot, status="active",
                        created_at=timestamp, expires_at=expires)
    db.add(proposal)
    invitation.status = "submitted"
    await db.flush()
    audit(db, "independent_proposal_submitted", evaluator_id, proposal.id)
    await refill_dispatch(db, request, details)
    return proposal_view(proposal, quote, rate), True


async def discard_proposal(db: AsyncSession, request_id: UUID, proposal_id: UUID, customer_id: UUID) -> ProposalView:
    request, details, _ = await owned_independent(db, customer_id, request_id, lock=True)
    proposal, quote, rate = await proposal_record(db, request_id, proposal_id)
    if proposal.status == "discarded":
        return proposal_view(proposal, quote, rate)
    require_collecting(request, details)
    require_active(proposal)
    proposal.status = "discarded"
    audit(db, "independent_proposal_discarded", customer_id, proposal.id)
    await refill_dispatch(db, request, details)
    return proposal_view(proposal, quote, rate)


async def select_proposal(
    db: AsyncSession, request_id: UUID, proposal_id: UUID, customer_id: UUID,
) -> tuple[BookingView, bool]:
    request, details, _ = await owned_independent(db, customer_id, request_id, lock=True)
    proposal, quote, rate = await proposal_record(db, request_id, proposal_id)
    if request.status == "confirmed" and proposal.status == "accepted":
        return booking_view(await read_request(db, request_id, InspectionRequest.company_id.is_(None))), False
    require_collecting(request, details)
    require_active(proposal)
    if await current_policy(db, quote.market_id, rate.service_type_id, rate.vehicle_class_id, rate.modality):
        raise HTTPException(409, detail={"code": "USE_MANAGED_CHECKOUT"})
    invitation = await db.get(DispatchInvitation, proposal.invitation_id)

    # A savepoint rolls back the attempted booking, including a failed GiST
    # insert, while letting us retire the unavailable proposal and refill its slot.
    try:
        async with db.begin_nested():
            result, created = await confirm_booking(
                db, RequestRecord(request, quote, rate, None, None), invitation.evaluator_id, customer_id,
                provider_name=proposal.provider_name,
            )
    except HTTPException as error:
        if error.status_code != 409 or error.detail.get("code") not in AVAILABILITY_ERRORS:
            raise
        proposal.status = "unavailable"
        audit(db, "independent_proposal_unavailable", customer_id, proposal.id)
        request, details, _ = await owned_independent(db, customer_id, request_id)
        await refill_dispatch(db, request, details)
        raise AuthRejected(409, error.detail["code"]) from None

    proposal.status = "accepted"
    await db.flush()
    await close_dispatch(db, request_id, status="closed")
    audit(db, "independent_proposal_accepted", customer_id, proposal.id)
    return result, created
