from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.auth.repositories.authentication import audit
from app.modules.catalog.models.service_type import ServiceType, VehicleClass
from app.modules.checkout.schemas.checkout import Rules
from app.modules.checkout.services.policy import band, current_policy, within_band
from app.modules.providers.models.provider import Provider
from app.modules.pricing.models.rate import ProviderRate, RateVersion
from app.modules.pricing.schemas.rate import RateInput, RateView


def rate_view(rate: ProviderRate, revision: RateVersion, currency: str) -> RateView:
    return RateView(
        id=rate.id, provider_id=rate.provider_id, service_type_id=rate.service_type_id,
        vehicle_class_id=rate.vehicle_class_id, modality=rate.modality, version=revision.version,
        base_minor=revision.base_minor, duration_minutes=revision.duration_minutes,
        active=revision.active, created_at=revision.created_at, currency=currency,
    )


async def store_rate(
    db: AsyncSession, provider_id: UUID, service_type_id: UUID, vehicle_class_id: UUID,
    modality: str, data: RateInput, actor_id: UUID, currency: str,
) -> RateView:
    service = await db.get(ServiceType, service_type_id)
    vehicle = await db.get(VehicleClass, vehicle_class_id)
    if not service or not vehicle:
        raise HTTPException(404, detail={"code": "CATALOG_ENTRY_NOT_FOUND"})
    if data.active and (not service.active or not vehicle.active):
        raise HTTPException(409, detail={"code": "CATALOG_ENTRY_INACTIVE"})
    if data.active:
        provider = await db.get(Provider, provider_id)
        policy = await current_policy(db, provider.market_id, service_type_id, vehicle_class_id, modality)
        rules = Rules.model_validate(policy.rules) if policy else None
        if rules and not within_band(data.base_minor, rules):
            raise HTTPException(422, detail={"code": "RATE_OUTSIDE_PLATFORM_BAND", "currency": currency, **band(rules)})
    rate = await db.scalar(select(ProviderRate).where(
        ProviderRate.provider_id == provider_id, ProviderRate.service_type_id == service_type_id,
        ProviderRate.vehicle_class_id == vehicle_class_id, ProviderRate.modality == modality,
    ))
    duration = data.duration_minutes or service.default_duration_minutes
    if rate is None:
        rate = ProviderRate(provider_id=provider_id, service_type_id=service_type_id,
                            vehicle_class_id=vehicle_class_id, modality=modality, current_version=1)
        db.add(rate)
        await db.flush()
    else:
        previous = await db.get(RateVersion, (rate.id, rate.current_version))
        if (previous.base_minor, previous.duration_minutes, previous.active) == (data.base_minor, duration, data.active):
            return rate_view(rate, previous, currency)
        rate.current_version += 1
    revision = RateVersion(
        rate_id=rate.id, version=rate.current_version, base_minor=data.base_minor,
        duration_minutes=duration, active=data.active, created_at=now(),
    )
    db.add(revision)
    audit(db, "provider_rate_updated", actor_id, rate.id)
    return rate_view(rate, revision, currency)
