from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.bookings.models.booking import Booking
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.inspections.models.rating import InspectionRating
from app.modules.pricing.models.rate import ProviderRate, Quote
from app.modules.providers.models.provider import Provider
from app.modules.providers.schemas.provider import PublicProviderProfile
from app.modules.providers.services.provider import provider_view
from app.modules.requests.models.inspection_request import InspectionRequest


def provider_ratings():
    return (
        select(ProviderRate.provider_id, func.count().label("rating_count"), func.avg(InspectionRating.stars).label("rating"))
        .select_from(InspectionRating)
        .join(Booking, Booking.id == InspectionRating.booking_id)
        .join(InspectionRequest, InspectionRequest.id == Booking.request_id)
        .join(Quote, Quote.id == InspectionRequest.quote_id)
        .join(ProviderRate, ProviderRate.id == Quote.rate_id)
        .group_by(ProviderRate.provider_id)
    )


async def public_profile(db: AsyncSession, provider: Provider) -> PublicProviderProfile:
    details = {}
    if provider.evaluator_id is not None:
        evaluator = await db.get(EvaluatorProfile, provider.evaluator_id)
        if evaluator is not None:
            details = evaluator.personal_details or {}

    row = (await db.execute(provider_ratings().where(ProviderRate.provider_id == provider.id))).one_or_none()
    return PublicProviderProfile(
        **provider_view(provider).model_dump(),
        city=details.get("city") or None,
        bio=details.get("bio") or None,
        photo=details.get("photo") or None,
        rating=float(row.rating) if row is not None else None,
        rating_count=row.rating_count if row is not None else 0,
    )
