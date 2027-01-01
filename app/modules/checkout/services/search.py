import asyncio
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import now
from app.modules.bookings.schedule_rules import validate_scheduled_start
from app.modules.availability.services.availability import (
    eligible_evaluator_schedules, fits_weekly_hours, free_evaluator_schedules, free_independent_evaluator,
)
from app.modules.centers.models.center import Center, CenterService
from app.modules.checkout.models.checkout import Checkout, CheckoutOffer, CheckoutPolicy, CheckoutQuote, DispatchProfile
from app.modules.checkout.schemas.checkout import CheckoutInput, CustomerPrice, LocationOption, PriceView, Rules, SearchInput
from app.modules.checkout.services.policy import current_policy, price_for_checkout, within_band
from app.modules.checkout.services.reputation import provider_signals
from app.modules.eligibility.models.coverage import HomeCoverage
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.markets.models.market import Market
from app.modules.pricing.models.rate import Quote
from app.modules.proposals.models.proposal import Proposal
from app.modules.pricing.repositories.rate import priced_providers
from app.modules.pricing.schemas.rate import ServiceSlot
from app.modules.pricing.services.quote import (
    MAP_CONCURRENCY,
    Price,
    QuoteBasis,
    candidate,
    charge_quote_budget,
    distance_for,
    great_circle_meters,
    require_customer,
    store_quote,
    validate_slot,
)
from app.modules.providers.models.provider import Provider
from app.modules.vehicles.models.vehicle import VehicleModel
from app.modules.vehicles.repositories.catalog import published_models
from app.modules.vehicles.services.intelligence import cached_intelligence

MAX_CANDIDATES = 36


@dataclass
class Match:
    basis: QuoteBasis
    provider_name: str
    company_id: UUID | None
    reputation_bps: int | None
    experience_bps: int | None
    fulfillment_bps: int | None
    available_count: int
    recent_assignments: int
    distance_meters: int = 0
    radius_index: int = 0
    score: int = 0
    criteria_warnings: list[str] = field(default_factory=list)


async def find_policy(db: AsyncSession, data: SearchInput) -> tuple[CheckoutPolicy, Rules]:
    policy = await current_policy(db, data.market_id, data.service_type_id, data.vehicle_class_id, data.modality)
    if policy is None:
        raise HTTPException(409, detail={"code": "CHECKOUT_POLICY_REQUIRED"})
    return policy, Rules.model_validate(policy.rules)


def service_slot(data: SearchInput, rules: Rules, *, starts_at: datetime | None = None) -> ServiceSlot:
    starts = starts_at or data.starts_at or now() + timedelta(minutes=rules.now_lead_minutes)
    return ServiceSlot(starts_at=starts, service_type_id=data.service_type_id,
                       vehicle_class_id=data.vehicle_class_id, modality=data.modality,
                       destination=data.location if data.modality == "home" else None)


async def candidate_rows(
    db: AsyncSession, data: SearchInput, slot: ServiceSlot, provider_id: UUID | None = None,
    center_id: UUID | None = None, *, company_only: bool = False, enforce_home_coverage: bool = False,
    excluded_provider_ids: set[UUID] | None = None,
):
    near = (data.location.latitude, data.location.longitude)
    query = priced_providers(slot).where(Provider.market_id == data.market_id)
    if company_only:
        query = query.where(Provider.company_id.is_not(None))
    if provider_id is not None:
        query = query.where(Provider.id == provider_id)
    if excluded_provider_ids:
        query = query.where(Provider.id.not_in(excluded_provider_ids))
    if center_id is not None:
        query = query.where(Provider.id == select(Center.provider_id).where(Center.id == center_id).scalar_subquery())
    if slot.modality == "home":
        lat = HomeCoverage.latitude - near[0]
        lng = HomeCoverage.longitude - near[1]
        covered = HomeCoverage.provider_id.is_not(None)
        query = query.outerjoin(HomeCoverage, HomeCoverage.provider_id == Provider.id).where(
            covered if enforce_home_coverage else or_(covered, Provider.accept_any_request.is_(True)),
        ).order_by(lat * lat + lng * lng)
    else:
        lat = Center.latitude - near[0]
        lng = Center.longitude - near[1]
        nearest = select(func.min(lat * lat + lng * lng)).select_from(Center).join(CenterService).where(
            Center.provider_id == Provider.id, Center.active.is_(True),
            CenterService.service_type_id == slot.service_type_id,
        ).correlate(Provider).scalar_subquery()
        query = query.order_by(nearest.asc().nulls_last())

    return (await db.execute(query.order_by(Provider.id).limit(MAX_CANDIDATES))).all()


async def load_candidates(
    db: AsyncSession, data: SearchInput, slot: ServiceSlot, rules: Rules, *,
    automatic: bool, provider_id: UUID | None = None, center_id: UUID | None = None, company_only: bool = False,
    excluded_provider_ids: set[UUID] | None = None,
) -> list[Match]:
    near = (data.location.latitude, data.location.longitude)
    rows = await candidate_rows(db, data, slot, provider_id, center_id, company_only=company_only,
                                enforce_home_coverage=rules.enforce_home_coverage,
                                excluded_provider_ids=excluded_provider_ids)
    roaming = automatic and slot.modality == "home" and not rules.enforce_home_coverage
    if not rows:
        return []
    matching_ids = [row[0].id for row in rows]
    profiles = {profile.provider_id: profile.signals for profile in (await db.scalars(
        select(DispatchProfile).where(DispatchProfile.provider_id.in_(matching_ids))
    )).all()}
    signals = await provider_signals(db, matching_ids)
    counts = dict((await db.execute(
        select(CheckoutOffer.provider_id, func.count()).join(
            Checkout, Checkout.id == CheckoutOffer.checkout_id,
        ).where(
            CheckoutOffer.provider_id.in_(matching_ids), CheckoutOffer.status == "accepted",
            Checkout.status == "assigned",
            CheckoutOffer.notified_at >= now() - timedelta(days=30),
        ).group_by(CheckoutOffer.provider_id)
    )).all())

    matches = []
    for row in rows:
        provider, market, _, rate, _ = row
        history = signals[provider.id]
        if not rules.required_capabilities.issubset(profiles.get(provider.id, {}).get("capabilities", [])):
            continue
        if (not automatic or slot.modality == "center") and not within_band(rate.base_minor, rules):
            continue
        basis = await candidate(
            db, slot, row, slot.starts_at, center_id, near=near,
            duration_minutes=rules.duration_minutes if automatic and slot.modality == "home" else None,
            require_availability=not roaming, allow_unrestricted_coverage=not rules.enforce_home_coverage,
        )
        if basis is None:
            continue
        origin = basis.origin if basis.center is None else (basis.center.latitude, basis.center.longitude)
        meters = round(great_circle_meters(origin, near)) if origin else 0
        if meters > rules.radii_km[-1] * 1000 and provider_id is None and not automatic and not basis.accept_any_request:
            continue
        capabilities = sorted(rules.required_technician_capabilities)
        if basis.accept_any_request:
            if await db.scalar(free_independent_evaluator(
                provider, basis.starts_at, basis.ends_at, capabilities=capabilities,
            )) is None:
                continue
            warnings = ["price_outside_range"] if automatic and not within_band(rate.base_minor, rules) else []
            matches.append(Match(basis, provider.display_name, provider.company_id,
                                 history["reputation_bps"], history["experience_bps"],
                                 history["fulfillment_bps"], 1, counts.get(provider.id, 0), meters,
                                 criteria_warnings=warnings))
            continue
        all_schedules = list(await db.scalars(eligible_evaluator_schedules(provider)))
        qualified_schedules = list(await db.scalars(
            eligible_evaluator_schedules(provider, capabilities=capabilities),
        ))
        schedules = list(await db.scalars(free_evaluator_schedules(
            provider, basis.starts_at, basis.ends_at, capabilities=capabilities,
        )))
        if capabilities:
            if provider.evaluator_id is not None:
                evaluator_profile = await db.get(EvaluatorProfile, provider.evaluator_id)
                if not evaluator_profile or not set(capabilities).issubset(evaluator_profile.capabilities):
                    continue
            elif all_schedules and not qualified_schedules:
                continue
        # Calendar conflicts remain a hard stop. Weekly hours are a soft preference
        # for roaming automatic requests and are shown to the evaluator as a warning.
        if all_schedules and not schedules:
            continue
        if not qualified_schedules and provider.company_id is not None:
            continue
        available_count = sum(fits_weekly_hours(hours, basis.starts_at, basis.ends_at, market.timezone)
                              for hours in schedules)
        if available_count == 0 and not roaming:
            continue
        warnings = []
        if automatic and slot.modality == "home":
            if not all_schedules:
                warnings.append("schedule_not_configured")
            elif available_count == 0:
                warnings.append("outside_schedule")
            if not within_band(rate.base_minor, rules):
                warnings.append("price_outside_range")
        matches.append(Match(basis, provider.display_name, provider.company_id,
                             history["reputation_bps"], history["experience_bps"],
                             history["fulfillment_bps"], max(1, available_count),
                             counts.get(provider.id, 0), meters, criteria_warnings=warnings))
    return matches


async def rank_matches(
    slot: ServiceSlot, rules: Rules, matches: list[Match], *, restrict_radius: bool,
) -> list[Match]:
    gate = asyncio.Semaphore(MAP_CONCURRENCY)

    async def measure(match: Match) -> Match | None:
        if slot.modality == "home":
            async with gate:
                try:
                    match.distance_meters = await distance_for(match.basis, slot)
                except HTTPException as error:
                    if error.status_code == 422:
                        return None
                    raise
        radius = 0 if match.basis.accept_any_request else next(
            (index for index, km in enumerate(rules.radii_km) if match.distance_meters <= km * 1000), None,
        )
        if radius is None and restrict_radius:
            return None
        match.radius_index = radius if radius is not None else len(rules.radii_km)
        if radius is None and "outside_customer_radius" not in match.criteria_warnings:
            match.criteria_warnings.append("outside_customer_radius")
        proximity = None if slot.modality == "home" and match.basis.origin is None else max(
            0, 10_000 - match.distance_meters * 10 // rules.radii_km[-1],
        )
        availability = 10_000 - 5_000 // match.available_count
        fairness = 10_000 // (1 + match.recent_assignments)
        signals = (proximity, match.reputation_bps, match.fulfillment_bps, availability,
                   match.experience_bps, fairness)
        match.score = sum(weight * (signal if signal is not None else 5_000)
                          for weight, signal in zip(rules.weights.model_dump().values(), signals, strict=True))
        return match

    results = await asyncio.gather(*(measure(match) for match in matches), return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException):
            raise result
    return sorted((match for match in results if match is not None),
                  key=lambda match: (match.radius_index, -match.score, match.distance_meters, match.basis.provider_id))


async def search(
    db: AsyncSession, customer_id: UUID, data: SearchInput, *, automatic: bool = False,
    provider_id: UUID | None = None, center_id: UUID | None = None,
) -> tuple[CheckoutPolicy, Rules, ServiceSlot, list[Match]]:
    await charge_quote_budget(db, customer_id, estimate=provider_id is None and not automatic)
    market = await db.get(Market, data.market_id)
    if market is None or not market.active:
        raise HTTPException(404, detail={"code": "MARKET_NOT_FOUND"})
    policy, rules = await find_policy(db, data)
    slot = service_slot(data, rules)
    validate_slot(slot)
    matches = await load_candidates(db, data, slot, rules, automatic=automatic,
                                    provider_id=provider_id, center_id=center_id)
    await db.commit()
    ranked = await rank_matches(slot, rules, matches,
                                restrict_radius=provider_id is None and (
                                    not automatic or slot.modality == "center" or rules.enforce_home_coverage))
    return policy, rules, slot, ranked


def price_match(rules: Rules, data: SearchInput, match: Match, *, automatic: bool, extras: set[str]) -> PriceView:
    meters = 0
    if data.modality == "home":
        meters = rules.automatic_billable_meters if automatic else match.distance_meters
    return price_for_checkout(rules, match.basis.currency,
                              rules.base_minor if automatic and data.modality == "home" else match.basis.base_minor, meters, extras)


def match_view(match: Match, price: PriceView) -> dict:
    return {
        **location_option(match).model_dump(),
        "reputation_bps": match.reputation_bps, "experience_bps": match.experience_bps,
        "fulfillment_bps": match.fulfillment_bps, "available_evaluators": match.available_count,
        "starts_at": match.basis.starts_at, "ends_at": match.basis.ends_at,
        "price": CustomerPrice.model_validate(price.model_dump()),
    }


def location_option(match: Match) -> LocationOption:
    return LocationOption(
        provider_id=match.basis.provider_id, provider_name=match.provider_name, company_id=match.company_id,
        center_id=match.basis.center_id, center=match.basis.center, distance_meters=match.distance_meters,
    )


async def preview(
    db: AsyncSession, customer_id: UUID, data: CheckoutInput, *, proposal: tuple[Proposal, Quote] | None = None,
) -> tuple[CheckoutQuote, int]:
    if data.starts_at is not None and proposal is None:
        validate_scheduled_start(data.starts_at, now())
    if data.vehicle_model_id is not None:
        selected = (await db.execute(published_models().where(VehicleModel.id == data.vehicle_model_id))).one_or_none()
        if selected is None:
            raise HTTPException(404, detail={"code": "VEHICLE_MODEL_NOT_FOUND"})
        model, category = selected
        if data.vehicle_class_id != category.id:
            raise HTTPException(422, detail={"code": "VEHICLE_MODEL_CATEGORY_MISMATCH"})
        vehicle_name = f"{model.make} {model.model}"
        data = data.model_copy(update={"vehicle_description": f"{vehicle_name[:95].rstrip()} {data.vehicle_year}"})
    automatic = data.channel == "automatic"
    policy, rules, slot, matches = await search(
        db, customer_id, data, automatic=automatic, provider_id=data.provider_id, center_id=data.center_id,
    )
    waiting = not matches and automatic and data.center_id is None
    if not matches and not waiting:
        raise HTTPException(409, detail={"code": "NO_ELIGIBLE_PROVIDER"})
    await require_customer(db, customer_id)
    current, _ = await find_policy(db, data)
    if current.id != policy.id:
        raise HTTPException(409, detail={"code": "CHECKOUT_RULES_CHANGED"})
    validate_slot(slot)
    timestamp = now()
    if proposal:
        offered, original = proposal
        match = matches[0]
        if match.basis.ends_at != original.ends_at or not within_band(original.base_minor, rules):
            raise HTTPException(409, detail={"code": "PROPOSAL_TERMS_UNAVAILABLE"})
        match.basis = replace(match.basis, base_minor=original.base_minor, rate_version=original.rate_version)
    prices = [price_match(rules, data, match, automatic=automatic, extras=data.extras) for match in matches]
    if waiting:
        # A center can quote within the published band. Authorize its upper bound explicitly.
        base = rules.base_minor * (10_000 + rules.variation_bps) // 10_000 if data.modality == "center" else rules.base_minor
        distance = rules.automatic_billable_meters if data.modality == "home" else 0
        price = price_for_checkout(rules, (await db.get_one(Market, data.market_id)).currency, base, distance, data.extras)
    else:
        price = max(prices, key=lambda item: item.total_minor)
    details = data.model_dump(mode="json")
    if waiting:
        details["wait_for_candidates"] = True
    if data.meeting_address is None or data.modality != "home":
        details.pop("meeting_address", None)
    if data.vin is not None:
        details["vehicle_intelligence"] = await cached_intelligence(db, data.vin)
    if data.modality == "center" and automatic:
        details["price_is_maximum"] = waiting or any(item.total_minor < price.total_minor for item in prices)
    details["extras"] = sorted(data.extras)
    if automatic and data.modality == "home":
        areas = dict.fromkeys((round(origin[0], 2), round(origin[1], 2)) for m in matches if (origin := m.basis.origin))
        details["map_areas"] = [{"latitude": lat, "longitude": lng} for lat, lng in areas]
    details["rules"] = policy.rules
    ends_at = max((match.basis.ends_at for match in matches),
                  default=slot.starts_at + timedelta(minutes=rules.duration_minutes))
    details["duration_minutes"] = int((ends_at - slot.starts_at).total_seconds() // 60)
    details["location_options"] = [
        location_option(match).model_dump(mode="json") for match in matches
        if not automatic or data.modality == "center"
    ]
    expires_at = min(slot.starts_at, timestamp + timedelta(minutes=get_settings().quote_ttl_minutes))
    if proposal:
        expires_at = min(expires_at, offered.expires_at)
        if expires_at <= timestamp:
            raise HTTPException(409, detail={"code": "PROPOSAL_UNAVAILABLE"})
        details["proposal_id"] = str(offered.id)
        details["proposal_request_id"] = str(offered.request_id)
    quote = CheckoutQuote(customer_id=customer_id, policy_id=policy.id, channel=data.channel, timing=data.timing,
                          details=details, price=price.model_dump(), starts_at=slot.starts_at,
                          created_at=timestamp, expires_at=expires_at)
    db.add(quote)
    await db.flush()
    await store_offers(db, quote, slot, list(zip(matches, prices, strict=True)))
    return quote, policy.version


async def store_offers(
    db: AsyncSession, quote: CheckoutQuote, slot: ServiceSlot, candidates: list[tuple[Match, PriceView]], *, first_rank: int = 0,
    deadline: datetime | None = None,
) -> None:
    for rank, (match, price) in enumerate(candidates, start=first_rank):
        stored_price = Price(
            base_minor=price.base_minor, travel_minor=price.travel_minor, tax_minor=price.tax_minor,
            total_minor=price.total_minor, distance_meters=match.distance_meters if slot.modality == "home" else 0,
            service_minor=price.service_minor, extras_minor=sum(price.extras.values()),
        )
        booking_quote = await store_quote(db, quote.customer_id, slot, match.basis, stored_price.distance_meters,
                                          price=stored_price, deadline=deadline or quote.expires_at)
        details = {"distance_meters": match.distance_meters, "origin": match.basis.origin,
                   "criteria_warnings": match.criteria_warnings, "price": price.model_dump()}
        if match.basis.center_id is not None and quote.details.get("wait_for_candidates"):
            details["location_option"] = location_option(match).model_dump(mode="json")
        db.add(CheckoutOffer(
            checkout_id=quote.id, booking_quote_id=booking_quote.id, provider_id=match.basis.provider_id,
            rank=rank, radius_index=match.radius_index, status="queued",
            details=details,
        ))
