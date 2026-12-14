from sqlalchemy import and_, exists, or_, select

from app.modules.catalog.models.service_type import ServiceType, VehicleClass
from app.modules.centers.models.center import Center, CenterService
from app.modules.eligibility.models.coverage import HomeCoverage
from app.modules.markets.models.market import Market, TravelPolicy
from app.modules.pricing.models.rate import ProviderRate, RateVersion
from app.modules.providers.models.provider import Provider
from app.modules.providers.repositories.provider import published_providers


def published_center_service(service_type_id):
    return exists(
        select(Center.id).join(CenterService, CenterService.center_id == Center.id)
        .where(Center.provider_id == ProviderRate.provider_id, Center.active.is_(True),
               CenterService.service_type_id == service_type_id)
    )


def current_versions():
    return ProviderRate.__table__.join(
        RateVersion, and_(RateVersion.rate_id == ProviderRate.id, RateVersion.version == ProviderRate.current_version),
    )


def available_rates():
    return select(ProviderRate, RateVersion).select_from(current_versions()).join(
        ServiceType, ServiceType.id == ProviderRate.service_type_id,
    ).join(VehicleClass, VehicleClass.id == ProviderRate.vehicle_class_id).where(
        RateVersion.active.is_(True), ServiceType.active.is_(True), VehicleClass.active.is_(True),
    )


def public_rates(accepts_any_location):
    has_coverage = exists(select(HomeCoverage.provider_id).where(HomeCoverage.provider_id == ProviderRate.provider_id))
    return available_rates().where(or_(
        and_(ProviderRate.modality == "home", or_(accepts_any_location, has_coverage)),
        and_(ProviderRate.modality == "center", published_center_service(ProviderRate.service_type_id)),
    ))


def priced_providers(slot):
    return published_providers().add_columns(Market, ProviderRate, RateVersion, TravelPolicy).join(
        ProviderRate, ProviderRate.provider_id == Provider.id,
    ).join(RateVersion, and_(RateVersion.rate_id == ProviderRate.id,
                             RateVersion.version == ProviderRate.current_version)).join(
        ServiceType, ServiceType.id == ProviderRate.service_type_id,
    ).join(VehicleClass, VehicleClass.id == ProviderRate.vehicle_class_id).join(
        TravelPolicy, and_(TravelPolicy.market_id == Market.id, TravelPolicy.version == Market.policy_version),
    ).where(
        ProviderRate.service_type_id == slot.service_type_id, ProviderRate.vehicle_class_id == slot.vehicle_class_id,
        ProviderRate.modality == slot.modality, RateVersion.active.is_(True),
        ServiceType.active.is_(True), VehicleClass.active.is_(True),
    )


def estimate_providers(slot):
    query = priced_providers(slot).where(Provider.market_id == slot.market_id, Provider.evaluator_id.is_not(None))
    if slot.modality == "center":
        return query.where(published_center_service(slot.service_type_id)).order_by(Provider.id)
    # Prioritize nearby operating bases while final eligibility uses great-circle
    # distance followed by the server-computed road distance.
    destination = slot.destination
    latitude_delta = HomeCoverage.latitude - destination.latitude
    longitude_delta = HomeCoverage.longitude - destination.longitude
    return query.outerjoin(HomeCoverage, HomeCoverage.provider_id == Provider.id).where(
        or_(HomeCoverage.provider_id.is_not(None), Provider.accept_any_request.is_(True)),
    ).order_by(
        latitude_delta * latitude_delta + longitude_delta * longitude_delta, Provider.id,
    )
