from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.checkout.schemas.checkout import CheckoutInput
from app.modules.checkout.services.search import preview
from app.modules.dispatch.services.invitation import require_collecting
from app.modules.eligibility.schemas.coverage import Coordinates
from app.modules.proposals.services.proposal import proposal_record, require_active
from app.modules.requests.services.independent import owned_independent


async def preview_proposal(
    db: AsyncSession, customer_id: UUID, request_id: UUID, proposal_id: UUID, extras: set[str],
):
    request, details, _ = await owned_independent(db, customer_id, request_id)
    require_collecting(request, details)
    proposal, quote, rate = await proposal_record(db, request_id, proposal_id)
    require_active(proposal)
    if quote.center_id:
        location = Coordinates(latitude=quote.center_snapshot["latitude"], longitude=quote.center_snapshot["longitude"])
    else:
        location = Coordinates(latitude=quote.destination_latitude, longitude=quote.destination_longitude)
    data = CheckoutInput(
        market_id=quote.market_id, service_type_id=rate.service_type_id, vehicle_class_id=rate.vehicle_class_id,
        modality=rate.modality, timing="scheduled", starts_at=quote.starts_at, location=location, channel="direct",
        provider_id=rate.provider_id, center_id=quote.center_id, extras=extras,
    )
    return await preview(db, customer_id, data, proposal=(proposal, quote))
