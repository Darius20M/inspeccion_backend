from datetime import UTC, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import now
from app.modules.auth.repositories.authentication import limit
from app.modules.bookings.schedule_rules import MIN_SCHEDULE_LEAD
from app.modules.checkout.schemas.checkout import GuidedSearchInput, ProviderSlotsInput, ProviderSlotsView
from app.modules.checkout.services import alternatives, search
from app.modules.markets.models.market import Market
from app.modules.pricing.services.quote import require_customer
from app.modules.providers.services.provider import get_public_provider


async def available_slots(
    db: AsyncSession, customer_id: UUID, provider_id: UUID, data: ProviderSlotsInput,
) -> ProviderSlotsView:
    await require_customer(db, customer_id)
    settings = get_settings()
    await limit(db, "checkout_slots_user", str(customer_id), settings.quote_ip_limit, 900)
    await db.commit()
    provider = await get_public_provider(db, provider_id)
    if provider.market_id != data.market_id:
        raise HTTPException(404, detail={"code": "PROVIDER_NOT_FOUND"})
    market = await db.get(Market, provider.market_id)
    zone = ZoneInfo(market.timezone)
    timestamp = now()
    earliest = timestamp + MIN_SCHEDULE_LEAD
    latest = timestamp + timedelta(days=settings.quote_horizon_days)
    result = ProviderSlotsView(
        day=data.day, first_day=earliest.astimezone(zone).date(), last_day=latest.astimezone(zone).date(), starts_at=[],
    )
    if not result.first_day <= data.day <= result.last_day:
        return result

    # Step in UTC between local midnights to represent repeated or skipped local hours correctly.
    midnight = datetime.combine(data.day, time.min, zone).astimezone(UTC)
    next_midnight = datetime.combine(data.day + timedelta(days=1), time.min, zone).astimezone(UTC)
    times = [midnight + step * alternatives.SLOT_STEP
             for step in range((next_midnight - midnight) // alternatives.SLOT_STEP)
             if earliest <= midnight + step * alternatives.SLOT_STEP <= latest]
    if not times:
        return result
    criteria = GuidedSearchInput(
        **data.model_dump(exclude={"day", "center_id"}), channel="direct", timing="scheduled", starts_at=times[0],
    )
    _, rules = await search.find_policy(db, criteria)
    slot = search.service_slot(criteria, rules)
    probes = await alternatives.calendar_probes(db, criteria, slot, rules, times, provider_id=provider_id, center_id=data.center_id)
    # The calendar pass checks every slot together. Verify provider eligibility and road coverage once
    # against a free slot, since the selected provider, service and destination are shared by the day.
    if not probes:
        return result
    criteria = criteria.model_copy(update={"starts_at": probes[0][0]})
    selected = search.service_slot(criteria, rules)
    matches = await search.load_candidates(
        db, criteria, selected, rules, automatic=False, provider_id=provider_id, center_id=data.center_id,
    )
    await db.commit()
    if await search.rank_matches(selected, rules, matches, restrict_radius=False):
        cutoff = now() + MIN_SCHEDULE_LEAD
        result.starts_at = [start for start, _, _ in probes if start >= cutoff]
    return result
