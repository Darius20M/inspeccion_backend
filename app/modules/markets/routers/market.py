from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select

from app.api.dependencies import Database
from app.modules.auth.services.authorization import PlatformAdmin, auth_ip_budget
from app.modules.catalog.schemas.service_type import Code
from app.modules.markets.models.market import Market, TravelPolicy
from app.modules.markets.schemas.market import (
    Country,
    MarketCreate,
    MarketUpdate,
    MarketView,
    TravelPolicyInput,
    TravelPolicyView,
)
from app.modules.markets.services.market import (
    active_markets,
    create_market,
    update_market,
    update_policy,
)

router = APIRouter(tags=["markets"], dependencies=[Depends(auth_ip_budget)])
PageLimit = Annotated[int, Query(ge=1, le=100)]


@router.get("/markets", response_model=list[MarketView])
async def list_markets(db: Database, after: UUID | None = None, limit: PageLimit = 30):
    query = active_markets()
    if after:
        query = query.where(Market.id > after)
    return (await db.scalars(query.order_by(Market.id).limit(limit))).all()


@router.get("/admin/markets", response_model=list[MarketView])
async def list_all_markets(db: Database, identity: PlatformAdmin, after: UUID | None = None, limit: PageLimit = 30):
    query = select(Market)
    if after:
        query = query.where(Market.id > after)
    return (await db.scalars(query.order_by(Market.id).limit(limit))).all()


@router.post("/admin/markets/{country}/{code}", status_code=201, response_model=MarketView)
async def add_market(country: Country, code: Code, data: MarketCreate, db: Database, identity: PlatformAdmin):
    return await create_market(db, country, code, data, identity.user.id)


@router.put("/admin/markets/{market_id}", response_model=MarketView)
async def change_market(market_id: UUID, data: MarketUpdate, db: Database, identity: PlatformAdmin):
    return await update_market(db, market_id, data, identity.user.id)


@router.put("/admin/markets/{market_id}/travel-policy", response_model=TravelPolicyView)
async def change_policy(market_id: UUID, data: TravelPolicyInput, db: Database, identity: PlatformAdmin):
    return await update_policy(db, market_id, data, identity.user.id)


@router.get("/admin/markets/{market_id}/travel-policies", response_model=list[TravelPolicyView])
async def policy_history(
    market_id: UUID, db: Database, identity: PlatformAdmin,
    before_version: Annotated[int | None, Query(ge=1)] = None, limit: PageLimit = 30,
):
    if not await db.get(Market, market_id):
        raise HTTPException(404, detail={"code": "MARKET_NOT_FOUND"})
    query = select(TravelPolicy).where(TravelPolicy.market_id == market_id)
    if before_version is not None:
        query = query.where(TravelPolicy.version < before_version)
    return (await db.scalars(query.order_by(TravelPolicy.version.desc()).limit(limit))).all()
