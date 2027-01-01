from base64 import b64encode
from collections import defaultdict
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import case, exists, func, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from starlette.concurrency import run_in_threadpool

from app.modules.catalog.models.service_type import ServiceType
from app.modules.centers.models.center import Center, CenterService
from app.modules.companies.models.workspace import CompanyImage
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.inspections.models.rating import InspectionRating
from app.modules.markets.models.market import Market
from app.modules.pricing.models.rate import ProviderRate, RateVersion
from app.modules.pricing.repositories.rate import public_rates
from app.modules.pricing.schemas.rate import Modality
from app.modules.providers.models.provider import Provider
from app.modules.providers.repositories.provider import provider_directory_query, published_providers
from app.modules.providers.schemas.provider import ProviderDirectoryCard, ProviderDirectoryPage, ProviderKind
from app.modules.providers.services.provider import provider_view
from app.modules.providers.services.public_profile import provider_ratings
from app.modules.storage.services.profile_photo import MAX_PROFILE_PHOTO_LENGTH, sanitize_profile_photo

ACCENTED = "áéíóúüñàèìòùâêîôûäëïö"
FOLDED = "aeiouunaeiouaeiouaeio"
FOLD_TABLE = str.maketrans(ACCENTED, FOLDED)


CITY = EvaluatorProfile.personal_details["city"].as_string()


def with_card_columns(query):
    return query.outerjoin(EvaluatorProfile, EvaluatorProfile.user_id == Provider.evaluator_id).add_columns(
        Market.currency, CITY, EvaluatorProfile.personal_details["photo"].as_string())


def directory_rates():
    return public_rates(Provider.evaluator_id.is_not(None) & Provider.accept_any_request.is_(True)).join(
        Provider, Provider.id == ProviderRate.provider_id,
    )


def folded(column):
    return func.translate(func.lower(column), ACCENTED, FOLDED)


def name_priority(name, phrase: str):
    return case((name == phrase, 0), (name.startswith(phrase, autoescape=True), 1),
                (name.contains(phrase, autoescape=True), 2), else_=3)


def search_cards(query, term: str, city, after: UUID | None):
    words = term.lower().translate(FOLD_TABLE).split()
    if not words:
        return query.where(Provider.id > after) if after else query

    phrase = " ".join(words)
    name = folded(Provider.display_name)
    has_service = exists(select(CenterService.center_id).join(ServiceType).where(
        CenterService.center_id == Center.id, ServiceType.active.is_(True),
    ))
    center = select(Center.id).where(Center.provider_id == Provider.id, Center.active.is_(True), has_service)
    location = folded(city)
    market = folded(Market.name)
    center_name, center_address = folded(Center.name), folded(Center.address)
    for word in dict.fromkeys(words):
        in_center = center.where(or_(center_name.contains(word, autoescape=True), center_address.contains(word, autoescape=True)))
        query = query.where(or_(name.contains(word, autoescape=True), location.contains(word, autoescape=True),
                                market.contains(word, autoescape=True), exists(in_center)))

    priority = name_priority(name, phrase)
    if after:
        previous = aliased(Provider)
        cursor = select(name_priority(folded(previous.display_name), phrase)).where(previous.id == after).scalar_subquery()
        query = query.where(tuple_(priority, Provider.id) > tuple_(func.coalesce(cursor, 3), after))
    return query.order_by(None).order_by(priority, Provider.id)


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
                         after: UUID | None, limit: int, modality: Modality | None = None,
                         min_rating: int | None = None) -> ProviderDirectoryPage:
    query = with_card_columns(provider_directory_query(market_id, "", kind, None))
    rates = directory_rates()
    if modality:
        rates = rates.where(ProviderRate.modality == modality)
        query = query.where(Provider.id.in_(rates.with_only_columns(ProviderRate.provider_id)))
    if min_rating is not None:
        query = query.where(Provider.id.in_(provider_ratings().with_only_columns(ProviderRate.provider_id)
                                            .having(func.avg(InspectionRating.stars) >= min_rating)))
    query = search_cards(query, term, CITY, after)
    rows = (await db.execute(query.limit(limit + 1))).all()
    page = rows[:limit]
    if not page:
        return ProviderDirectoryPage(items=[], next_cursor=None)

    items = await cards_for(db, page, rates)
    return ProviderDirectoryPage(items=items, next_cursor=items[-1].id if len(rows) > limit else None)


async def provider_cards(db: AsyncSession, ids: list[UUID]) -> list[ProviderDirectoryCard]:
    """The cards of these providers, without the ones that are no longer published."""
    rows = (await db.execute(with_card_columns(published_providers()).where(Provider.id.in_(ids)))).all() if ids else []
    return await cards_for(db, rows, directory_rates()) if rows else []


async def cards_for(db: AsyncSession, page, rates) -> list[ProviderDirectoryCard]:
    ids = [row[0].id for row in page]
    ratings = {row.provider_id: row for row in await db.execute(provider_ratings().where(ProviderRate.provider_id.in_(ids)))}
    rates = rates.with_only_columns(ProviderRate.provider_id, ProviderRate.modality, func.min(RateVersion.base_minor)).where(
        ProviderRate.provider_id.in_(ids),
    ).group_by(ProviderRate.provider_id, ProviderRate.modality).order_by(ProviderRate.modality)
    prices = defaultdict(dict)
    for provider_id, modality, base in await db.execute(rates):
        prices[provider_id][modality] = base

    companies = {row[0].company_id: index for index, row in enumerate(page) if row[0].company_id}
    logos = await db.execute(select(CompanyImage.company_id, CompanyImage.data).where(
        CompanyImage.kind == "logo", CompanyImage.company_id.in_(companies)))
    for company_id, logo in logos:
        page[companies[company_id]] = (*page[companies[company_id]][:3], b64encode(logo).decode("ascii"))
    return await run_in_threadpool(directory_cards, page, ratings, prices)
