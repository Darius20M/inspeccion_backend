import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import asin, cos, radians, sin, sqrt
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import now
from app.integrations.maps import client as maps
from app.modules.auth.repositories.authentication import limit
from app.modules.availability.services.availability import (
    evaluator_is_available,
    fits_weekly_hours,
)
from app.modules.calendar.repositories.calendar_block import center_has_capacity
from app.modules.centers.models.center import Center, CenterService
from app.modules.eligibility.models.coverage import HomeCoverage
from app.modules.markets.models.market import Market
from app.modules.pricing.models.rate import ProviderRate, Quote
from app.modules.pricing.repositories.rate import estimate_providers, priced_providers
from app.modules.pricing.schemas.rate import (
    EstimateInput,
    EstimateView,
    QuoteCenter,
    QuoteInput,
    QuoteView,
    ServiceSlot,
)
from app.modules.providers.models.provider import Provider
from app.modules.users.models.user import User, UserRole

MAX_ESTIMATE_ROUTES = 12
MAX_ESTIMATE_CANDIDATES = 36
MAP_CONCURRENCY = 4


@dataclass(frozen=True)
class QuoteBasis:
    provider_id: UUID
    rate_id: UUID
    rate_version: int
    market_id: UUID
    policy_version: int
    currency: str
    base_minor: int
    included_meters: int
    per_km_minor: int
    tax_bps: int
    starts_at: datetime
    ends_at: datetime
    center_id: UUID | None
    center: QuoteCenter | None
    origin: maps.Point | None
    max_drive_meters: int | None
    accept_any_request: bool = False


@dataclass(frozen=True)
class Price:
    base_minor: int
    travel_minor: int
    tax_minor: int
    total_minor: int
    distance_meters: int
    service_minor: int = 0
    extras_minor: int = 0


def price_for(basis: QuoteBasis, meters: int) -> Price:
    return price_with_travel(basis.base_minor, basis.included_meters, basis.per_km_minor, basis.tax_bps,
                             meters, include_travel=basis.center_id is None)


def price_with_travel(base_minor: int, included_meters: int, per_km_minor: int, tax_bps: int, meters: int,
                      *, include_travel: bool = True) -> Price:
    travel = (max(0, meters - included_meters) * per_km_minor + 500) // 1000 if include_travel else 0
    taxable = base_minor + travel
    tax = (taxable * tax_bps + 5_000) // 10_000
    return Price(base_minor, travel, tax, taxable + tax, meters)


def great_circle_meters(a: maps.Point, b: maps.Point) -> float:
    lat1, lng1, lat2, lng2 = map(radians, (*a, *b))
    arc = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lng2 - lng1) / 2) ** 2
    return 12_742_000 * asin(sqrt(min(1.0, arc)))


def validate_slot(slot: ServiceSlot) -> datetime:
    start = slot.starts_at.astimezone(UTC)
    timestamp = now()
    if not timestamp < start <= timestamp + timedelta(days=get_settings().quote_horizon_days):
        raise HTTPException(422, detail={"code": "INVALID_QUOTE_START"})
    return start


async def require_customer(db: AsyncSession, customer_id: UUID) -> None:
    eligible = await db.scalar(select(User.id).join(UserRole, UserRole.user_id == User.id).where(
        User.id == customer_id, User.active.is_(True), User.email_verified_at.is_not(None),
        UserRole.role == "CUSTOMER", UserRole.status == "active",
    ))
    if eligible is None:
        raise HTTPException(403, detail={"code": "CUSTOMER_REQUIRED"})


async def charge_quote_budget(db: AsyncSession, customer_id: UUID, *, estimate: bool) -> None:
    await require_customer(db, customer_id)
    settings = get_settings()
    await limit(db, "estimate_user" if estimate else "quote_user", str(customer_id),
                settings.estimate_user_limit if estimate else settings.quote_user_limit, 900)
    await db.commit()


async def choose_center(
    db: AsyncSession, provider_id: UUID, slot: ServiceSlot, starts_at: datetime, ends_at: datetime,
    timezone: str, center_id: UUID | None, near: maps.Point | None = None,
) -> Center | None:
    query = (
        select(Center).join(CenterService, CenterService.center_id == Center.id)
        .where(Center.provider_id == provider_id, Center.active.is_(True),
               CenterService.service_type_id == slot.service_type_id)
    )
    if center_id is not None:
        query = query.where(Center.id == center_id)
    if near is not None:
        lat = Center.latitude - near[0]
        lng = Center.longitude - near[1]
        query = query.order_by(lat * lat + lng * lng)
    for center in (await db.scalars(query.order_by(Center.id))).all():
        if fits_weekly_hours(center.hours, starts_at, ends_at, timezone) and await center_has_capacity(
            db, center.id, center.capacity, starts_at, ends_at,
        ):
            return center
    return None


async def candidate(
    db: AsyncSession, slot: ServiceSlot, row, starts_at: datetime, center_id: UUID | None = None,
    *, duration_minutes: int | None = None, near: maps.Point | None = None,
    require_availability: bool = True, allow_unrestricted_coverage: bool = True,
) -> QuoteBasis | None:
    provider, market, rate, revision, policy = row
    ends_at = starts_at + timedelta(minutes=duration_minutes or revision.duration_minutes)
    origin = None
    max_drive_meters = None
    center_snapshot = None
    accept_any_request = (allow_unrestricted_coverage and slot.modality == "home"
                          and provider.evaluator_id is not None and provider.accept_any_request)
    if slot.modality == "home":
        coverage = await db.get(HomeCoverage, provider.id)
        if coverage is None and not accept_any_request:
            return None
        if coverage is not None:
            origin = (coverage.latitude, coverage.longitude)
            if not accept_any_request:
                max_drive_meters = coverage.max_drive_meters
                destination = (slot.destination.latitude, slot.destination.longitude)
                # Allow a small tolerance before checking the road distance.
                if great_circle_meters(origin, destination) > max_drive_meters + 50:
                    return None
    if require_availability and not await evaluator_is_available(db, provider, starts_at, ends_at, market.timezone):
        return None
    if slot.modality == "center":
        center = await choose_center(db, provider.id, slot, starts_at, ends_at, market.timezone, center_id, near)
        if not center:
            return None
        center_id = center.id
        center_snapshot = QuoteCenter(name=center.name, address=center.address,
                                      latitude=center.latitude, longitude=center.longitude)
    return QuoteBasis(
        provider.id, rate.id, revision.version, market.id, policy.version, market.currency, revision.base_minor,
        policy.included_meters, policy.per_km_minor, policy.tax_bps, starts_at, ends_at,
        center_id, center_snapshot, origin, max_drive_meters, accept_any_request,
    )


async def selected_candidate(db: AsyncSession, data: QuoteInput, starts_at: datetime) -> QuoteBasis:
    result = await db.execute(priced_providers(data).where(Provider.id == data.provider_id))
    row = result.one_or_none()
    basis = await candidate(db, data, row, starts_at, data.center_id) if row else None
    if basis is None:
        raise HTTPException(409, detail={"code": "OFFER_OR_SLOT_UNAVAILABLE"})
    return basis


async def distance_for(basis: QuoteBasis, slot: ServiceSlot) -> int:
    if basis.origin is None:
        return 0
    destination = (slot.destination.latitude, slot.destination.longitude)
    try:
        meters = await maps.driving_distance(basis.origin, destination)
    except HTTPException as error:
        if basis.accept_any_request and error.detail == {"code": "DRIVING_ROUTE_NOT_FOUND"}:
            return 0
        raise
    if basis.max_drive_meters is not None and meters > basis.max_drive_meters:
        raise HTTPException(422, detail={"code": "OUTSIDE_DRIVING_COVERAGE"})
    return meters


def quote_view(quote: Quote, rate: ProviderRate) -> QuoteView:
    return QuoteView(
        id=quote.id, provider_id=rate.provider_id, service_type_id=rate.service_type_id,
        vehicle_class_id=rate.vehicle_class_id, modality=rate.modality, market_id=quote.market_id,
        rate_id=quote.rate_id, rate_version=quote.rate_version, policy_version=quote.policy_version,
        center_id=quote.center_id, center=quote.center_snapshot,
        distance_meters=quote.distance_meters, currency=quote.currency,
        base_minor=quote.base_minor, travel_minor=quote.travel_minor, tax_minor=quote.tax_minor,
        total_minor=quote.total_minor, service_minor=quote.service_minor, extras_minor=quote.extras_minor, starts_at=quote.starts_at.astimezone(UTC),
        ends_at=quote.ends_at.astimezone(UTC), expires_at=quote.expires_at.astimezone(UTC),
    )


async def create_quote(db: AsyncSession, customer_id: UUID, data: QuoteInput) -> QuoteView:
    starts_at = validate_slot(data)
    await charge_quote_budget(db, customer_id, estimate=False)
    basis = await selected_candidate(db, data, starts_at)
    if basis.origin is not None:
        # Release the connection while waiting on Maps. Recheck the snapshot on
        # return so changes to price, coverage or eligibility invalidate the draft.
        await db.commit()
        meters = await distance_for(basis, data)
        db.expire_all()
        await require_customer(db, customer_id)
        refreshed = await selected_candidate(db, data, validate_slot(data))
        if refreshed != basis:
            raise HTTPException(409, detail={"code": "QUOTE_INPUTS_CHANGED"})
    else:
        meters = 0

    quote = await store_quote(db, customer_id, data, basis, meters)
    return quote_view(quote, await db.get(ProviderRate, quote.rate_id))


async def store_quote(
    db: AsyncSession, customer_id: UUID, data: ServiceSlot, basis: QuoteBasis, meters: int,
    *, deadline: datetime | None = None, price: Price | None = None, valid_until: datetime | None = None,
) -> Quote:
    price = price or price_for(basis, meters)
    timestamp = now()
    expires_at = min(basis.starts_at, valid_until or timestamp + timedelta(minutes=get_settings().quote_ttl_minutes))
    if deadline is not None:
        expires_at = min(expires_at, deadline)
    if expires_at <= timestamp:
        raise HTTPException(409, detail={"code": "OFFER_OR_SLOT_UNAVAILABLE"})
    quote = Quote(
        customer_id=customer_id, rate_id=basis.rate_id, rate_version=basis.rate_version,
        market_id=basis.market_id, policy_version=basis.policy_version, center_id=basis.center_id,
        center_snapshot=basis.center.model_dump() if basis.center else None,
        destination_latitude=data.destination.latitude if data.destination else None,
        destination_longitude=data.destination.longitude if data.destination else None,
        currency=basis.currency, base_minor=price.base_minor, travel_minor=price.travel_minor,
        tax_minor=price.tax_minor, total_minor=price.total_minor, service_minor=price.service_minor, extras_minor=price.extras_minor, distance_meters=price.distance_meters,
        starts_at=basis.starts_at, ends_at=basis.ends_at, created_at=timestamp, expires_at=expires_at,
    )
    db.add(quote)
    await db.flush()
    return quote


async def load_quote(db: AsyncSession, customer_id: UUID, quote_id: UUID) -> QuoteView:
    result = await db.execute(select(Quote, ProviderRate).join(ProviderRate, ProviderRate.id == Quote.rate_id).where(
        Quote.id == quote_id, Quote.customer_id == customer_id,
    ))
    row = result.one_or_none()
    if row is None:
        raise HTTPException(404, detail={"code": "QUOTE_NOT_FOUND"})
    return quote_view(*row)


async def range_estimate(db: AsyncSession, customer_id: UUID, data: EstimateInput) -> EstimateView:
    starts_at = validate_slot(data)
    await charge_quote_budget(db, customer_id, estimate=True)
    market = await db.get(Market, data.market_id)
    if not market or not market.active:
        raise HTTPException(404, detail={"code": "MARKET_NOT_FOUND"})
    minimum_samples, currency = market.estimate_min_samples, market.currency
    rows = (await db.execute(estimate_providers(data).limit(MAX_ESTIMATE_CANDIDATES))).all()
    eligible = []
    for row in rows:
        basis = await candidate(db, data, row, starts_at)
        if basis:
            eligible.append(basis)
            if len(eligible) == MAX_ESTIMATE_ROUTES:
                break
    await db.commit()

    totals = []
    if len(eligible) >= minimum_samples:
        gate = asyncio.Semaphore(MAP_CONCURRENCY)

        async def sample(basis: QuoteBasis) -> int | None:
            async with gate:
                try:
                    return price_for(basis, await distance_for(basis, data)).total_minor
                except HTTPException as error:
                    if error.status_code == 422:
                        return None
                    raise

        outcomes = await asyncio.gather(*(sample(basis) for basis in eligible), return_exceptions=True)
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                raise outcome
            if outcome is not None:
                totals.append(outcome)
    expires_at = min(starts_at, now() + timedelta(minutes=get_settings().quote_ttl_minutes))
    if expires_at <= now():
        raise HTTPException(409, detail={"code": "OFFER_OR_SLOT_UNAVAILABLE"})
    if len(totals) < minimum_samples:
        return EstimateView(status="insufficient_samples", currency=currency, min_minor=None,
                            max_minor=None, expires_at=expires_at)
    return EstimateView(status="available", currency=currency, min_minor=min(totals),
                        max_minor=max(totals), expires_at=expires_at)
