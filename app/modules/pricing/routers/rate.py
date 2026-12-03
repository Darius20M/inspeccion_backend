from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, exists, or_, select

from app.api.dependencies import Database
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.eligibility.models.coverage import HomeCoverage
from app.modules.markets.models.market import Market
from app.modules.platform.settings import require_module
from app.modules.pricing.models.rate import ProviderRate, RateVersion
from app.modules.pricing.repositories.rate import (
    available_rates,
    current_versions,
    published_center_service,
)
from app.modules.pricing.schemas.rate import (
    EstimateInput,
    EstimateView,
    Modality,
    QuoteInput,
    QuoteView,
    RateInput,
    RateView,
)
from app.modules.pricing.services.quote import create_quote, load_quote, range_estimate
from app.modules.pricing.services.rate import rate_view, store_rate
from app.modules.providers.services.provider import get_public_provider, manage_provider

router = APIRouter(tags=["pricing"], dependencies=[Depends(auth_ip_budget)])
PageLimit = Annotated[int, Query(ge=1, le=100)]


async def list_rates(db: Database, provider_id: UUID, currency: str, after: UUID | None, limit: int, *,
                     public: bool, accepts_any_location: bool = False):
    if public:
        has_coverage = True if accepts_any_location else exists(
            select(HomeCoverage.provider_id).where(HomeCoverage.provider_id == ProviderRate.provider_id),
        )
        query = available_rates().where(or_(
            and_(ProviderRate.modality == "home", has_coverage),
            and_(ProviderRate.modality == "center", published_center_service(ProviderRate.service_type_id)),
        ))
    else:
        query = select(ProviderRate, RateVersion).select_from(current_versions())
    query = query.where(ProviderRate.provider_id == provider_id)
    if after:
        query = query.where(ProviderRate.id > after)
    rows = (await db.execute(query.order_by(ProviderRate.id).limit(limit))).all()
    return [rate_view(rate, revision, currency) for rate, revision in rows]


@router.get("/providers/{provider_id}/rates", response_model=list[RateView])
async def public_rates(provider_id: UUID, db: Database, after: UUID | None = None, limit: PageLimit = 30):
    provider = await get_public_provider(db, provider_id)
    market = await db.get(Market, provider.market_id)
    return await list_rates(db, provider.id, market.currency, after, limit, public=True,
                            accepts_any_location=provider.evaluator_id is not None and provider.accept_any_request)


@router.get("/providers/{provider_id}/management/rates", response_model=list[RateView])
async def managed_rates(
    provider_id: UUID, db: Database, identity: CurrentUser, after: UUID | None = None, limit: PageLimit = 30,
):
    provider = await manage_provider(db, provider_id, identity.user.id)
    market = await db.get(Market, provider.market_id)
    return await list_rates(db, provider.id, market.currency, after, limit, public=False)


@router.get("/providers/{provider_id}/management/rates/{rate_id}/versions", response_model=list[RateView])
async def rate_history(
    provider_id: UUID, rate_id: UUID, db: Database, identity: CurrentUser,
    before_version: Annotated[int | None, Query(ge=1)] = None, limit: PageLimit = 30,
):
    provider = await manage_provider(db, provider_id, identity.user.id)
    rate = await db.get(ProviderRate, rate_id)
    if not rate or rate.provider_id != provider_id:
        raise HTTPException(404, detail={"code": "RATE_NOT_FOUND"})
    market = await db.get(Market, provider.market_id)
    query = select(RateVersion).where(RateVersion.rate_id == rate.id)
    if before_version is not None:
        query = query.where(RateVersion.version < before_version)
    versions = (await db.scalars(query.order_by(RateVersion.version.desc()).limit(limit))).all()
    return [rate_view(rate, revision, market.currency) for revision in versions]


@router.put(
    "/providers/{provider_id}/rates/{service_type_id}/{vehicle_class_id}/{modality}", response_model=RateView,
)
async def upsert_rate(
    provider_id: UUID, service_type_id: UUID, vehicle_class_id: UUID, modality: Modality,
    data: RateInput, db: Database, identity: CurrentUser,
):
    actor = await confirm_current_session(db, identity)
    provider = await manage_provider(db, provider_id, actor.id, lock=True)
    market = await db.get(Market, provider.market_id)
    return await store_rate(db, provider.id, service_type_id, vehicle_class_id, modality, data, actor.id, market.currency)


@router.post("/quotes", status_code=201, response_model=QuoteView, dependencies=[Depends(require_module("customer_booking"))])
async def quote_inspection(data: QuoteInput, db: Database, identity: CurrentUser):
    return await create_quote(db, identity.user.id, data)


@router.get("/quotes/{quote_id}", response_model=QuoteView)
async def read_quote(quote_id: UUID, db: Database, identity: CurrentUser):
    return await load_quote(db, identity.user.id, quote_id)


@router.post("/price-estimates", response_model=EstimateView, dependencies=[Depends(require_module("customer_booking"))])
async def estimate_inspection(data: EstimateInput, db: Database, identity: CurrentUser):
    return await range_estimate(db, identity.user.id, data)
