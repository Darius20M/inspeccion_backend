from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.auth.repositories.authentication import audit
from app.modules.markets.models.market import Market, TravelPolicy
from app.modules.markets.schemas.market import (
    MarketCreate,
    MarketUpdate,
    TravelPolicyInput,
)


async def create_market(db: AsyncSession, country: str, code: str, data: MarketCreate, actor_id: UUID) -> Market:
    query = insert(Market).values(country_code=country, code=code, policy_version=1,
                                  **data.model_dump(exclude={"travel_policy"})).on_conflict_do_nothing(
        index_elements=[Market.country_code, Market.code],
    ).returning(Market)
    market = await db.scalar(query)
    if market is None:
        raise HTTPException(409, detail={"code": "MARKET_EXISTS"})
    db.add(TravelPolicy(market_id=market.id, version=1, created_at=now(), **data.travel_policy.model_dump()))
    audit(db, "market_created", actor_id, market.id)
    return market


async def locked_market(db: AsyncSession, market_id: UUID) -> Market:
    market = await db.get(Market, market_id, with_for_update=True, populate_existing=True)
    if not market:
        raise HTTPException(404, detail={"code": "MARKET_NOT_FOUND"})
    return market


async def update_market(db: AsyncSession, market_id: UUID, data: MarketUpdate, actor_id: UUID) -> Market:
    market = await locked_market(db, market_id)
    market.name = data.name
    market.active = data.active
    market.estimate_min_samples = data.estimate_min_samples
    audit(db, "market_updated", actor_id, market.id)
    return market


async def update_policy(
    db: AsyncSession, market_id: UUID, data: TravelPolicyInput, actor_id: UUID,
) -> TravelPolicy:
    market = await locked_market(db, market_id)
    previous = await db.get(TravelPolicy, (market.id, market.policy_version))
    values = data.model_dump()
    if all(getattr(previous, field) == value for field, value in values.items()):
        return previous
    market.policy_version += 1
    policy = TravelPolicy(market_id=market.id, version=market.policy_version, created_at=now(), **values)
    db.add(policy)
    audit(db, "market_policy_updated", actor_id, market.id)
    return policy


def active_markets():
    return select(Market).where(Market.active.is_(True))
