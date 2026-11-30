from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import now
from app.modules.auth.repositories.authentication import audit, limit
from app.modules.dispatch.models.invitation import DispatchInvitation
from app.modules.dispatch.schemas.invitation import InvitationView
from app.modules.eligibility.schemas.coverage import Coordinates
from app.modules.pricing.models.rate import ProviderRate, Quote
from app.modules.pricing.repositories.rate import estimate_providers
from app.modules.pricing.schemas.rate import EstimateInput, QuoteInput, QuoteView
from app.modules.pricing.services.quote import (
    MAX_ESTIMATE_CANDIDATES,
    candidate,
    distance_for,
    quote_view,
    selected_candidate,
    store_quote,
)
from app.modules.proposals.models.proposal import PROPOSAL_CAPACITY, Proposal
from app.modules.providers.models.provider import Provider
from app.modules.requests.models.independent import IndependentRequest
from app.modules.requests.models.inspection_request import InspectionRequest

DISPATCH_RETRY = timedelta(seconds=30)


def dispatch_input(details: IndependentRequest) -> EstimateInput:
    destination = None
    if details.latitude is not None:
        destination = Coordinates(latitude=details.latitude, longitude=details.longitude)
    return EstimateInput(
        market_id=details.market_id, service_type_id=details.service_type_id,
        vehicle_class_id=details.vehicle_class_id, modality=details.modality,
        starts_at=details.starts_at, destination=destination,
    )


def invitation_view(invitation: DispatchInvitation, details: IndependentRequest) -> InvitationView:
    return InvitationView(
        id=invitation.id, request_id=details.request_id, market_id=details.market_id,
        service_type_id=details.service_type_id, vehicle_class_id=details.vehicle_class_id,
        provider_id=invitation.provider_id, center_id=invitation.center_id, modality=details.modality,
        starts_at=details.starts_at.astimezone(UTC), expires_at=invitation.expires_at.astimezone(UTC),
    )


def require_collecting(request: InspectionRequest, details: IndependentRequest) -> None:
    if request.status != "collecting" or details.closes_at <= now():
        raise HTTPException(409, detail={"code": "REQUEST_NOT_COLLECTING"})


async def close_dispatch(db: AsyncSession, request_id: UUID, *, status: str) -> None:
    await db.execute(update(DispatchInvitation).where(
        DispatchInvitation.request_id == request_id, DispatchInvitation.status == "pending",
    ).values(status=status))
    await db.execute(update(Proposal).where(
        Proposal.request_id == request_id, Proposal.status == "active",
    ).values(status=status))


async def expire_dispatch_entries(db: AsyncSession, request_id: UUID, timestamp: datetime) -> None:
    await db.execute(update(DispatchInvitation).where(
        DispatchInvitation.request_id == request_id, DispatchInvitation.status == "pending",
        DispatchInvitation.expires_at <= timestamp,
    ).values(status="expired"))
    await db.execute(update(Proposal).where(
        Proposal.request_id == request_id, Proposal.status == "active",
        Proposal.expires_at <= timestamp,
    ).values(status="expired"))


async def refill_dispatch(db: AsyncSession, request: InspectionRequest, details: IndependentRequest) -> None:
    """Advance one round while the caller holds the parent request row lock."""
    if request.status != "collecting":
        return
    timestamp = now()
    if details.closes_at <= timestamp:
        request.status = "expired"
        await close_dispatch(db, request.id, status="expired")
        return

    await expire_dispatch_entries(db, request.id, timestamp)
    invitation_count, invitation_deadline = (await db.execute(select(
        func.count(DispatchInvitation.id), func.min(DispatchInvitation.expires_at),
    ).where(DispatchInvitation.request_id == request.id, DispatchInvitation.status == "pending"))).one()
    proposal_count, proposal_deadline = (await db.execute(select(
        func.count(Proposal.id), func.min(Proposal.expires_at),
    ).where(Proposal.request_id == request.id, Proposal.status == "active"))).one()
    vacancies = PROPOSAL_CAPACITY - invitation_count - proposal_count
    if vacancies <= 0:
        details.candidate_offset = 0
        details.dispatch_at = min(value for value in (invitation_deadline, proposal_deadline, details.closes_at)
                                  if value is not None)
        return

    attempted = select(DispatchInvitation.id).where(
        DispatchInvitation.request_id == request.id, DispatchInvitation.evaluator_id == Provider.evaluator_id,
    ).exists()
    slot = dispatch_input(details)
    query = estimate_providers(slot).where(
        Provider.evaluator_id != details.customer_id, ~attempted,
    ).offset(details.candidate_offset).limit(MAX_ESTIMATE_CANDIDATES)
    rows = (await db.execute(query)).all()
    invitation_expires = min(details.closes_at, timestamp + timedelta(minutes=get_settings().invitation_ttl_minutes))
    added = 0
    for row in rows:
        basis = await candidate(db, slot, row, details.starts_at)
        if basis is None:
            continue
        provider = row[0]
        db.add(DispatchInvitation(request_id=request.id, evaluator_id=provider.evaluator_id,
                                  provider_id=provider.id, center_id=basis.center_id, status="pending",
                                  expires_at=invitation_expires))
        added += 1
        vacancies -= 1
        if not vacancies:
            break
    if vacancies > 0 and len(rows) == MAX_ESTIMATE_CANDIDATES:
        details.candidate_offset += len(rows) - added
    else:
        details.candidate_offset = 0
    details.dispatch_at = min(details.closes_at, timestamp + DISPATCH_RETRY,
                              *(deadline for deadline in (invitation_deadline, proposal_deadline)
                                if deadline is not None))


async def run_dispatch_round(db: AsyncSession) -> bool:
    row = (await db.execute(
        select(InspectionRequest, IndependentRequest).join(IndependentRequest).where(
            InspectionRequest.status == "collecting", IndependentRequest.dispatch_at <= now(),
        ).order_by(IndependentRequest.dispatch_at, InspectionRequest.id).limit(1)
        .with_for_update(of=InspectionRequest, skip_locked=True)
    )).one_or_none()
    if row is None:
        return False
    await refill_dispatch(db, *row)
    return True


async def owned_invitation(db: AsyncSession, invitation_id: UUID, evaluator_id: UUID, *, lock: bool = False):
    statement = (
        select(DispatchInvitation, InspectionRequest, IndependentRequest)
        .join(IndependentRequest, IndependentRequest.request_id == DispatchInvitation.request_id)
        .join(InspectionRequest, InspectionRequest.id == IndependentRequest.request_id)
        .where(DispatchInvitation.id == invitation_id, DispatchInvitation.evaluator_id == evaluator_id)
    )
    if lock:
        # Lock first, then read fresh invitation state after competing mutations.
        key = await db.scalar(statement.with_only_columns(InspectionRequest.id).with_for_update(of=InspectionRequest))
        if key is None:
            raise HTTPException(404, detail={"code": "INVITATION_NOT_FOUND"})
    row = (await db.execute(statement.execution_options(populate_existing=lock))).one_or_none()
    if row is None:
        raise HTTPException(404, detail={"code": "INVITATION_NOT_FOUND"})
    return row


def require_pending(invitation: DispatchInvitation, request: InspectionRequest, details: IndependentRequest) -> None:
    require_collecting(request, details)
    if invitation.status != "pending" or invitation.expires_at <= now():
        raise HTTPException(409, detail={"code": "INVITATION_UNAVAILABLE"})


async def reusable_preview(db: AsyncSession, invitation: DispatchInvitation) -> Quote | None:
    if invitation.preview_quote_id is not None:
        cached = await db.get(Quote, invitation.preview_quote_id)
        if cached and cached.expires_at > now():
            return cached
    return None


async def preview_invitation(db: AsyncSession, invitation_id: UUID, evaluator_id: UUID) -> QuoteView:
    invitation, request, details = await owned_invitation(db, invitation_id, evaluator_id)
    require_pending(invitation, request, details)
    basis_data = dispatch_input(details).model_dump(exclude={"market_id"})
    data = QuoteInput(**basis_data, center_id=invitation.center_id, provider_id=invitation.provider_id)
    basis = await selected_candidate(db, data, details.starts_at)
    await limit(db, "proposal_preview_user", str(evaluator_id), get_settings().quote_user_limit, 900)
    cached = await reusable_preview(db, invitation)
    if cached is not None:
        return quote_view(cached, await db.get(ProviderRate, cached.rate_id))

    await db.commit()
    meters = await distance_for(basis, data)
    db.expire_all()
    invitation, request, details = await owned_invitation(db, invitation_id, evaluator_id, lock=True)
    require_pending(invitation, request, details)
    latest_basis = await selected_candidate(db, data, details.starts_at)
    if latest_basis != basis:
        raise HTTPException(409, detail={"code": "QUOTE_INPUTS_CHANGED"})
    quote = await reusable_preview(db, invitation)
    if quote is None:
        quote = await store_quote(db, details.customer_id, data, basis, meters, deadline=details.closes_at)
        invitation.preview_quote_id = quote.id
    return quote_view(quote, await db.get(ProviderRate, quote.rate_id))


async def decline_invitation(db: AsyncSession, invitation_id: UUID, evaluator_id: UUID) -> None:
    invitation, request, details = await owned_invitation(db, invitation_id, evaluator_id, lock=True)
    if invitation.status == "declined":
        return
    require_pending(invitation, request, details)
    invitation.status = "declined"
    audit(db, "dispatch_invitation_declined", evaluator_id, invitation.id)
    await refill_dispatch(db, request, details)
