from datetime import timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import Float, Numeric, cast, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.bookings.models.journey import EvaluatorPresence
from app.modules.bookings.schemas.journey import JourneyFix
from app.modules.checkout.schemas.checkout import SearchInput
from app.modules.checkout.services import search
from app.modules.eligibility.schemas.coverage import Coordinates
from app.modules.pricing.services.quote import great_circle_meters, require_customer
from app.modules.providers.models.provider import Provider
from app.modules.providers.repositories.provider import published_providers
from app.roles.evaluator.models import SearchPresence
from app.roles.evaluator.presence import active_searches

PRESENCE_TTL = timedelta(seconds=70)


async def publish_presence(db: AsyncSession, actor_id: UUID, fix: JourneyFix) -> None:
    provider = await db.scalar(published_providers().where(Provider.evaluator_id == actor_id))
    if provider is None:
        raise HTTPException(403, detail={"code": "EVALUATOR_PRESENCE_FORBIDDEN"})
    if fix.accuracy_meters > 100:
        raise HTTPException(422, detail={"code": "JOURNEY_FIX_INACCURATE"})
    values = {
        "cell_latitude": round(fix.latitude, 2), "cell_longitude": round(fix.longitude, 2),
        "expires_at": now() + PRESENCE_TTL,
    }
    statement = insert(EvaluatorPresence).values(evaluator_id=actor_id, **values)
    await db.execute(statement.on_conflict_do_update(index_elements=[EvaluatorPresence.evaluator_id], set_=values))


async def remove_presence(db: AsyncSession, actor_id: UUID) -> None:
    await db.execute(delete(EvaluatorPresence).where(EvaluatorPresence.evaluator_id == actor_id))


async def purge_expired_presence(db: AsyncSession) -> None:
    await db.execute(delete(EvaluatorPresence).where(EvaluatorPresence.expires_at <= now()))


async def nearby_presence(db: AsyncSession, actor_id: UUID, data: SearchInput, *,
                          offered_providers: set[UUID] | None = None) -> list[Coordinates]:
    await require_customer(db, actor_id)
    if data.modality != "home" or data.timing != "now":
        return []
    _, rules = await search.find_policy(db, data)
    slot = search.service_slot(data, rules)
    matches = await search.load_candidates(db, data, slot, rules, automatic=True)
    providers = [match.basis.provider_id for match in matches if match.company_id is None
                 and (offered_providers is None or match.basis.provider_id in offered_providers)]
    if not providers:
        return []
    timestamp = now()
    evaluators = select(Provider.evaluator_id).where(Provider.id.in_(providers))
    # Only rounded cells leave the database. Prefer the current search over an older availability check-in.
    searching = active_searches(timestamp).with_only_columns(
        SearchPresence.user_id,
        cast(func.round(cast(SearchPresence.latitude, Numeric), 2), Float).label("latitude"),
        cast(func.round(cast(SearchPresence.longitude, Numeric), 2), Float).label("longitude"),
    ).where(SearchPresence.user_id.in_(evaluators)).cte("searching_evaluators")
    check_ins = select(EvaluatorPresence.cell_latitude, EvaluatorPresence.cell_longitude).where(
        EvaluatorPresence.evaluator_id.in_(evaluators), EvaluatorPresence.expires_at > timestamp,
        EvaluatorPresence.evaluator_id.not_in(select(searching.c.user_id)),
    )
    rows = await db.execute(select(searching.c.latitude, searching.c.longitude).union(check_ins))
    origin = (data.location.latitude, data.location.longitude)
    nearby = sorted((great_circle_meters(origin, tuple(cell)), tuple(cell)) for cell in rows)
    return [Coordinates(latitude=lat, longitude=lng) for meters, (lat, lng) in nearby[:12]
            if meters <= rules.radii_km[-1] * 1_000]


async def nearby_centers(db: AsyncSession, data: SearchInput) -> list[Coordinates]:
    _, rules = await search.find_policy(db, data)
    slot = search.service_slot(data, rules)
    matches = await search.load_candidates(db, data, slot, rules, automatic=False)
    locations = dict.fromkeys(
        (match.basis.center.latitude, match.basis.center.longitude)
        for match in sorted(matches, key=lambda match: match.distance_meters)
        if match.basis.center is not None
    )
    return [Coordinates(latitude=lat, longitude=lng) for lat, lng in list(locations)[:12]]
