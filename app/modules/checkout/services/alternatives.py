from collections import defaultdict
from datetime import UTC, datetime, timedelta
from itertools import groupby
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import now
from app.modules.availability.models.availability import Availability
from app.modules.availability.services.availability import eligible_evaluator_schedules, fits_weekly_hours
from app.modules.bookings.schedule_rules import MIN_SCHEDULE_LEAD, validate_scheduled_start
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.calendar.repositories.calendar_block import fits_center_capacity, overlapping_blocks
from app.modules.centers.models.center import Center, CenterService
from app.modules.checkout.schemas.checkout import (
    CheckoutInput, GuidedSearchInput, GuidedSearchOption, GuidedSearchView, Rules, SearchStage,
)
from app.modules.checkout.services import search
from app.modules.checkout.services.policy import current_policy, within_band
from app.modules.eligibility.schemas.coverage import Coordinates
from app.modules.markets.models.market import Market
from app.modules.pricing.schemas.rate import ServiceSlot
from app.modules.pricing.services.quote import charge_quote_budget, great_circle_meters, validate_slot

MAX_OPTIONS = 5
SLOT_STEP = timedelta(minutes=30)
LOOKAHEAD = timedelta(days=7)


def result(stage: SearchStage, data: GuidedSearchInput, rules: Rules, matches: list[search.Match]) -> GuidedSearchView:
    automatic = data.channel == "automatic"
    limit = 1 if automatic and data.modality == "home" else MAX_OPTIONS
    options = []
    for match in matches[:limit]:
        quote_input = CheckoutInput(
            **data.model_dump(exclude={"company_only"}),
            provider_id=None if automatic else match.basis.provider_id,
            center_id=match.basis.center_id,
        )
        price = search.price_match(rules, data, match, automatic=automatic, extras=set())
        view = search.match_view(match, price)
        options.append(GuidedSearchOption(**view, quote_input=quote_input))
    areas = dict.fromkeys(
        (round(origin[0], 2), round(origin[1], 2)) for match in matches[:MAX_OPTIONS] if (origin := match.basis.origin)
    ) if data.modality == "home" else {}
    return GuidedSearchView(stage=stage, options=options, map_areas=[
        Coordinates(latitude=latitude, longitude=longitude) for latitude, longitude in areas
    ])


async def at_requested_time(
    db: AsyncSession, data: GuidedSearchInput, slot: ServiceSlot, rules: Rules,
) -> list[search.Match]:
    matches = await search.load_candidates(
        db, data, slot, rules, automatic=data.channel == "automatic", company_only=data.company_only,
    )
    await db.commit()
    return await search.rank_matches(slot, rules, matches, restrict_radius=True)


async def future_probes(
    db: AsyncSession, data: GuidedSearchInput, slot: ServiceSlot, rules: Rules,
) -> list[tuple[datetime, UUID, UUID | None]]:
    start = max(slot.starts_at.astimezone(UTC), now() + MIN_SCHEDULE_LEAD)
    first = start.replace(minute=(start.minute // 30) * 30, second=0, microsecond=0) + SLOT_STEP
    end = min(start + LOOKAHEAD, now() + timedelta(days=get_settings().quote_horizon_days))
    times = [first + step * SLOT_STEP for step in range(max(0, (end - first) // SLOT_STEP + 1))]
    return await calendar_probes(db, data, slot, rules, times)


async def calendar_probes(
    db: AsyncSession, data: GuidedSearchInput, slot: ServiceSlot, rules: Rules, times: list[datetime],
    *, provider_id: UUID | None = None, center_id: UUID | None = None,
) -> list[tuple[datetime, UUID, UUID | None]]:
    if not times:
        return []
    rows = await search.candidate_rows(db, data, slot, provider_id, center_id, company_only=data.company_only,
                                       enforce_home_coverage=rules.enforce_home_coverage)
    automatic = data.channel == "automatic"
    providers = [row for row in rows if (automatic and slot.modality == "home") or within_band(row[3].base_minor, rules)]
    if not providers:
        return []
    schedules = {}
    for provider, *_ in providers:
        if (not rules.enforce_home_coverage and slot.modality == "home"
                and provider.evaluator_id is not None and provider.accept_any_request):
            schedules[provider.id] = [(None, provider.evaluator_id)]
            continue
        query = eligible_evaluator_schedules(provider, capabilities=sorted(rules.required_technician_capabilities))
        schedules[provider.id] = (await db.execute(query.add_columns(Availability.evaluator_id))).all()
    evaluator_ids = {evaluator_id for entries in schedules.values() for _, evaluator_id in entries}
    if not evaluator_ids:
        return []

    centers = defaultdict(list)
    center_ids = set()
    if slot.modality == "center":
        near = (data.location.latitude, data.location.longitude)
        query = select(Center).join(CenterService).where(
            Center.provider_id.in_(schedules), Center.active.is_(True), CenterService.service_type_id == slot.service_type_id,
        )
        if center_id is not None:
            query = query.where(Center.id == center_id)
        for center in await db.scalars(query):
            distance = great_circle_meters((center.latitude, center.longitude), near)
            if center_id is not None or distance <= rules.radii_km[-1] * 1000:
                centers[center.provider_id].append((distance, center.id, center))
                center_ids.add(center.id)
        for entries in centers.values():
            entries.sort()

    evaluator_blocks = defaultdict(list)
    center_blocks = defaultdict(list)
    blocks = await db.execute(select(
        CalendarBlock.evaluator_id, CalendarBlock.center_id, CalendarBlock.starts_at, CalendarBlock.ends_at,
    ).where(
        or_(CalendarBlock.evaluator_id.in_(evaluator_ids), CalendarBlock.center_id.in_(center_ids)),
        *overlapping_blocks(times[0], times[-1] + timedelta(hours=8)),
    ))
    for evaluator_id, center_id, left, right in blocks:
        evaluator_blocks[evaluator_id].append((left, right))
        center_blocks[center_id].append((left, right))

    probes = []
    for provider, market, _, rate, _ in providers:
        duration = timedelta(minutes=rules.duration_minutes if automatic and slot.modality == "home" else rate.duration_minutes)
        for starts_at in times:
            ends_at = starts_at + duration
            if not any(
                (hours is None or fits_weekly_hours(hours, starts_at, ends_at, market.timezone))
                and all(right <= starts_at or left >= ends_at for left, right in evaluator_blocks[evaluator_id])
                for hours, evaluator_id in schedules[provider.id]
            ):
                continue
            if slot.modality == "home":
                probes.append((starts_at, provider.id, None))
                if provider_id is None:
                    break
                continue
            center = next((center for _, _, center in centers[provider.id] if
                           fits_weekly_hours(center.hours, starts_at, ends_at, market.timezone)
                           and fits_center_capacity(center_blocks[center.id], center.capacity, starts_at, ends_at)), None)
            if center is not None:
                probes.append((starts_at, provider.id, center.id))
                if provider_id is None:
                    break
    return sorted(probes)


async def next_available(
    db: AsyncSession, data: GuidedSearchInput, slot: ServiceSlot, rules: Rules,
) -> GuidedSearchView | None:
    probes = await future_probes(db, data, slot, rules)
    for starts_at, group in groupby(probes, key=lambda probe: probe[0]):
        if starts_at <= now():
            continue
        scheduled = data.model_copy(update={"timing": "scheduled", "starts_at": starts_at})
        next_slot = search.service_slot(scheduled, rules)
        matches = []
        for _, provider_id, center_id in group:
            matches.extend(await search.load_candidates(
                db, scheduled, next_slot, rules, automatic=data.channel == "automatic",
                provider_id=provider_id, center_id=center_id, company_only=data.company_only,
            ))
        await db.commit()
        ranked = await search.rank_matches(next_slot, rules, matches, restrict_radius=True)
        if ranked:
            return result("next_slot", scheduled, rules, ranked)
    return None


async def guided_search(db: AsyncSession, customer_id: UUID, data: GuidedSearchInput) -> GuidedSearchView:
    if data.starts_at is not None:
        validate_scheduled_start(data.starts_at, now())
    await charge_quote_budget(db, customer_id, estimate=True)
    market = await db.get(Market, data.market_id)
    if market is None or not market.active:
        raise HTTPException(404, detail={"code": "MARKET_NOT_FOUND"})
    _, rules = await search.find_policy(db, data)
    slot = search.service_slot(data, rules)
    validate_slot(slot)
    matches = await at_requested_time(db, data, slot, rules)
    exact = [match for match in matches if match.radius_index == 0]
    if exact:
        return result("exact", data, rules, exact)

    center_search = None
    center_matches = []
    if data.modality == "home":
        center_policy = await current_policy(db, data.market_id, data.service_type_id, data.vehicle_class_id, "center")
        if center_policy is not None:
            center_data = data.model_copy(update={"modality": "center"})
            center_rules = Rules.model_validate(center_policy.rules)
            center_slot = search.service_slot(center_data, center_rules)
            center_search = (center_data, center_slot, center_rules)
            center_matches = await at_requested_time(db, center_data, center_slot, center_rules)
            center_matches.sort(key=lambda match: match.distance_meters)
            nearby = [match for match in center_matches if match.radius_index == 0]
            if nearby:
                return result("nearby_center", center_data, center_rules, nearby)
    if matches:
        return result("wider_radius", data, rules, matches)
    if center_matches:
        return result("wider_center", center_data, center_rules, center_matches)
    next_slot = await next_available(db, data, slot, rules)
    if next_slot is None and center_search is not None:
        next_slot = await next_available(db, *center_search)
    return next_slot or GuidedSearchView(stage="unavailable", options=[])
