from collections import defaultdict
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.markets.models.market import Market
from app.modules.pricing.models.rate import ProviderRate, RateVersion
from app.modules.pricing.repositories.rate import public_rates
from app.modules.providers.models.provider import Provider
from app.modules.providers.repositories.provider import provider_directory_query
from app.modules.providers.schemas.provider import ProviderDirectoryCard, ProviderDirectoryPage, ProviderKind
from app.modules.providers.services.provider import provider_view
from app.modules.providers.services.public_profile import provider_ratings
from app.modules.storage.services.profile_photo import MAX_PROFILE_PHOTO_LENGTH, sanitize_profile_photo


def directory_photo(source: str | None) -> str | None:
    if not source or len(source) > MAX_PROFILE_PHOTO_LENGTH:
        return None
    try:
        return sanitize_profile_photo(source, "PROVIDER_PHOTO_INVALID", size=320)
    except HTTPException:
        return None


def directory_cards(rows, ratings, prices) -> list[ProviderDirectoryCard]:
    cards = []
    for provider, currency, city, photo in rows:
        rating = ratings.get(provider.id)
        rates = prices[provider.id]
        cards.append(ProviderDirectoryCard(
            **provider_view(provider).model_dump(), city=city or None, photo=directory_photo(photo),
            rating=float(rating.rating) if rating else None, rating_count=rating.rating_count if rating else 0,
            modalities=list(rates), base_minor=min(rates.values(), default=None), currency=currency,
        ))
    return cards


async def directory_page(db: AsyncSession, market_id: UUID, term: str, kind: ProviderKind | None,
                         after: UUID | None, limit: int) -> ProviderDirectoryPage:
    query = provider_directory_query(market_id, term, kind, after).outerjoin(
        EvaluatorProfile, EvaluatorProfile.user_id == Provider.evaluator_id,
    ).add_columns(Market.currency, EvaluatorProfile.personal_details["city"].as_string(),
                  EvaluatorProfile.personal_details["photo"].as_string())
    rows = (await db.execute(query.limit(limit + 1))).all()
    page = rows[:limit]
    if not page:
        return ProviderDirectoryPage(items=[], next_cursor=None)

    ids = [row[0].id for row in page]
    ratings = {row.provider_id: row for row in await db.execute(provider_ratings().where(ProviderRate.provider_id.in_(ids)))}
    rates = public_rates(Provider.evaluator_id.is_not(None) & Provider.accept_any_request.is_(True)).join(
        Provider, Provider.id == ProviderRate.provider_id,
    ).with_only_columns(ProviderRate.provider_id, ProviderRate.modality, func.min(RateVersion.base_minor)).where(
        ProviderRate.provider_id.in_(ids),
    ).group_by(ProviderRate.provider_id, ProviderRate.modality).order_by(ProviderRate.modality)
    prices = defaultdict(dict)
    for provider_id, modality, base in await db.execute(rates):
        prices[provider_id][modality] = base

    items = await run_in_threadpool(directory_cards, page, ratings, prices)
    return ProviderDirectoryPage(items=items, next_cursor=items[-1].id if len(rows) > limit else None)
