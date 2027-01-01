from datetime import UTC
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.auth.repositories.authentication import audit
from app.modules.catalog.models.service_type import ServiceType, VehicleClass
from app.modules.checkout.models.checkout import CheckoutPolicy, DispatchProfile
from app.modules.checkout.schemas.checkout import PriceView, Rules
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.markets.models.market import Market
from app.modules.providers.models.provider import Provider


async def current_policy(
    db: AsyncSession, market_id: UUID, service_id: UUID, vehicle_id: UUID, modality: str,
) -> CheckoutPolicy | None:
    return await db.scalar(select(CheckoutPolicy).where(
        CheckoutPolicy.market_id == market_id, CheckoutPolicy.service_type_id == service_id,
        CheckoutPolicy.vehicle_class_id == vehicle_id, CheckoutPolicy.modality == modality,
    ).order_by(CheckoutPolicy.version.desc()).limit(1))


def policy_view(policy: CheckoutPolicy) -> dict:
    return {"id": policy.id, "version": policy.version, "created_at": policy.created_at.astimezone(UTC), "rules": policy.rules}


async def publish(
    db: AsyncSession, market_id: UUID, service_id: UUID, vehicle_id: UUID, modality: str,
    rules: Rules, actor_id: UUID | None,
) -> CheckoutPolicy:
    market = await db.get(Market, market_id, with_for_update=True)
    if not market or not await db.get(ServiceType, service_id) or not await db.get(VehicleClass, vehicle_id):
        raise HTTPException(404, detail={"code": "CHECKOUT_CATALOG_NOT_FOUND"})
    current = await current_policy(db, market_id, service_id, vehicle_id, modality)
    data = rules.model_dump(mode="json", exclude_none=True)
    if not rules.enforce_home_coverage:
        data.pop("enforce_home_coverage")
    data["required_capabilities"] = sorted(rules.required_capabilities)
    data["required_technician_capabilities"] = sorted(rules.required_technician_capabilities)
    if current and current.rules == data:
        return current
    row = CheckoutPolicy(
        market_id=market_id, service_type_id=service_id, vehicle_class_id=vehicle_id, modality=modality,
        version=current.version + 1 if current else 1, rules=data, created_at=now(), created_by=actor_id,
    )
    db.add(row)
    await db.flush()
    audit(db, "checkout_policy_published", actor_id, row.id)
    return row


async def update_profile(db: AsyncSession, provider_id: UUID, capabilities: set[str], actor_id: UUID) -> dict:
    if not await db.get(Provider, provider_id, with_for_update=True):
        raise HTTPException(404, detail={"code": "PROVIDER_NOT_FOUND"})
    profile = await db.get(DispatchProfile, provider_id)
    if profile is None:
        profile = DispatchProfile(provider_id=provider_id)
        db.add(profile)
    profile.signals = {"capabilities": sorted(capabilities)}
    profile.updated_at = now()
    profile.updated_by = actor_id
    audit(db, "checkout_dispatch_profile_updated", actor_id, provider_id)
    return profile.signals


async def update_technician(db: AsyncSession, evaluator_id: UUID, capabilities: set[str], actor_id: UUID) -> dict:
    profile = await db.get(EvaluatorProfile, evaluator_id, with_for_update=True)
    if profile is None:
        raise HTTPException(404, detail={"code": "EVALUATOR_NOT_FOUND"})
    profile.capabilities = sorted(capabilities)
    audit(db, "checkout_technician_capabilities_updated", actor_id, evaluator_id)
    return {"evaluator_id": evaluator_id, "capabilities": profile.capabilities}


def within_band(base: int, rules: Rules) -> bool:
    return abs(base - rules.base_minor) * 10_000 <= rules.base_minor * rules.variation_bps


def band(rules: Rules) -> dict[str, int]:
    """The lowest and highest price that fit, in whole units so they can be typed."""
    room = rules.base_minor * rules.variation_bps // 10_000
    return {"minimum_minor": -((room - rules.base_minor) // 100) * 100, "maximum_minor": (rules.base_minor + room) // 100 * 100}


def bps(amount: int, rate: int) -> int:
    return (amount * rate + 5_000) // 10_000


def price_for_checkout(
    rules: Rules, currency: str, base: int, meters: int, requested_extras: set[str],
) -> PriceView:
    if not requested_extras.issubset(rules.extras):
        raise HTTPException(422, detail={"code": "CHECKOUT_EXTRA_UNAVAILABLE"})
    extras = {key: rules.extras[key] for key in sorted(requested_extras)}
    travel = (max(0, meters - rules.included_meters) * rules.per_km_minor + 500) // 1000
    subtotal = base + travel + rules.service_minor + sum(extras.values())
    tax = bps(subtotal, rules.tax_bps)
    total = subtotal + tax
    commission = bps(base, rules.commission_bps)
    processing = bps(total, rules.processing_bps) + rules.processing_fixed_minor
    return PriceView(
        currency=currency, base_minor=base, travel_minor=travel, service_minor=rules.service_minor,
        extras=extras, tax_minor=tax, total_minor=total, commission_minor=commission,
        processing_minor=processing, provider_net_minor=base + travel + sum(extras.values()) - commission,
        platform_net_minor=commission + rules.service_minor - processing, billable_meters=meters,
    )
