"""Search signals computed from what really happened, so nobody types a provider's score."""
from datetime import timedelta
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.bookings.models.booking import Booking
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.inspections.models.inspection import Inspection
from app.modules.inspections.models.rating import InspectionRating
from app.modules.pricing.models.rate import ProviderRate, Quote
from app.modules.requests.models.inspection_request import InspectionRequest

MIN_RATINGS = 5
MIN_BOOKINGS = 10
RECENT_BOOKINGS = 30
FULL_EXPERIENCE = 100
NEUTRAL = 5_000
EMPTY = {"rating": None, "rating_count": 0, "reputation_bps": None, "accepted": 0, "cancelled": 0, "fulfillment_bps": None,
         "completed": 0, "experience_bps": NEUTRAL}


def booked(*columns, provider_ids: list[UUID]):
    return (select(ProviderRate.provider_id, *columns).select_from(Booking)
            .join(InspectionRequest, InspectionRequest.id == Booking.request_id)
            .join(Quote, Quote.id == InspectionRequest.quote_id)
            .join(ProviderRate, ProviderRate.id == Quote.rate_id)
            .where(ProviderRate.provider_id.in_(provider_ids)))


async def provider_signals(db: AsyncSession, provider_ids: list[UUID]) -> dict[UUID, dict]:
    """A signal stays empty, which the ranking reads as 50 %, until there is enough history to be fair."""
    signals = {provider_id: dict(EMPTY) for provider_id in provider_ids}
    if not provider_ids:
        return signals

    ratings = booked(func.count(), func.avg(InspectionRating.stars), provider_ids=provider_ids).join(
        InspectionRating, InspectionRating.booking_id == Booking.id).group_by(ProviderRate.provider_id)
    for provider_id, count, average in (await db.execute(ratings)).all():
        signals[provider_id].update(rating=float(average), rating_count=count)
        if count >= MIN_RATINGS:
            signals[provider_id]["reputation_bps"] = round((float(average) - 1) / 4 * 10_000)

    # Same exceptions as the evaluator's cancellation history: forgiven ones and regrets within two minutes.
    forgiven = InspectionRequest.cancellation_review["excused"].as_boolean()
    failed = and_(InspectionRequest.cancelled_by_kind.in_(("evaluator", "company")),
                  InspectionRequest.cancelled_at >= Booking.confirmed_at + timedelta(minutes=2),
                  or_(forgiven.is_(None), forgiven.is_(False)))
    place = func.row_number().over(partition_by=ProviderRate.provider_id, order_by=(Booking.confirmed_at.desc(), Booking.id.desc()))
    recent = booked(failed.label("failed"), place.label("place"), provider_ids=provider_ids).subquery()
    fulfillment = select(recent.c.provider_id, func.count(), func.count().filter(recent.c.failed)).where(
        recent.c.place <= RECENT_BOOKINGS).group_by(recent.c.provider_id)
    for provider_id, accepted, cancelled in (await db.execute(fulfillment)).all():
        signals[provider_id].update(accepted=accepted, cancelled=cancelled)
        if accepted >= MIN_BOOKINGS:
            signals[provider_id]["fulfillment_bps"] = 10_000 - round(cancelled / accepted * 10_000)

    completed = booked(func.count(), provider_ids=provider_ids).join(Inspection, Inspection.booking_id == Booking.id).join(
        CalendarBlock, CalendarBlock.id == Booking.calendar_block_id).where(
        InspectionRequest.status == "confirmed", Inspection.status == "submitted", CalendarBlock.status == "completed",
    ).group_by(ProviderRate.provider_id)
    for provider_id, count in (await db.execute(completed)).all():
        signals[provider_id].update(
            completed=count, experience_bps=NEUTRAL + NEUTRAL * min(count, FULL_EXPERIENCE) // FULL_EXPERIENCE)
    return signals
