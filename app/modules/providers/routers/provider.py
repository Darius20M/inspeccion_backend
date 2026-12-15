from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select

from app.api.dependencies import Database
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.companies.services.company import company_access
from app.modules.pricing.schemas.rate import Modality
from app.modules.providers.models.provider import Provider
from app.modules.providers.repositories.provider import provider_directory_query
from app.modules.providers.schemas.provider import (
    IndependentProviderInput, IndependentProviderView, ProviderDirectoryPage, ProviderInput, ProviderKind, ProviderView,
    PublicProviderProfile,
)
from app.modules.providers.services.directory import directory_page
from app.modules.providers.services.public_profile import public_profile
from app.modules.providers.services.provider import (
    get_public_provider,
    independent_provider_view,
    provider_not_found,
    provider_view,
    require_independent,
    upsert_provider,
)

router = APIRouter(tags=["providers"], dependencies=[Depends(auth_ip_budget)])


@router.get("/providers", response_model=list[ProviderView])
async def list_providers(
    db: Database, market_id: UUID, after: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    q: Annotated[str, Query(max_length=100)] = "",
    kind: ProviderKind | None = None,
):
    query = provider_directory_query(market_id, q, kind, after)
    rows = (await db.scalars(query.limit(limit))).all()
    return [provider_view(row) for row in rows]


@router.get("/provider-directory", response_model=ProviderDirectoryPage)
async def list_directory_cards(
    db: Database, market_id: UUID, after: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=24)] = 12,
    q: Annotated[str, Query(max_length=100)] = "", kind: ProviderKind | None = None,
    modality: Modality | None = None,
    min_rating: Annotated[int | None, Query(ge=1, le=5)] = None,
):
    return await directory_page(db, market_id, q, kind, after, limit, modality, min_rating)


@router.get("/providers/{provider_id}", response_model=ProviderView)
async def read_provider(provider_id: UUID, db: Database):
    return provider_view(await get_public_provider(db, provider_id))


@router.get("/providers/{provider_id}/profile", response_model=PublicProviderProfile)
async def read_public_profile(provider_id: UUID, db: Database):
    return await public_profile(db, await get_public_provider(db, provider_id))


@router.put("/me/provider", response_model=IndependentProviderView)
async def save_independent(data: IndependentProviderInput, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    return independent_provider_view(await upsert_provider(db, user.id, data, accept_any_request=data.accept_any_request))


@router.get("/me/provider", response_model=IndependentProviderView)
async def read_independent(db: Database, identity: CurrentUser):
    await require_independent(db, identity.user.id)
    row = await db.scalar(select(Provider).where(Provider.evaluator_id == identity.user.id))
    if row is None:
        raise provider_not_found()
    return independent_provider_view(row)


@router.put("/companies/{company_id}/provider", response_model=ProviderView)
async def save_company(company_id: UUID, data: ProviderInput, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    return provider_view(await upsert_provider(db, user.id, data, company_id))


@router.get("/companies/{company_id}/provider", response_model=ProviderView)
async def read_company_provider(company_id: UUID, db: Database, identity: CurrentUser):
    await company_access(db, company_id, identity.user.id, manage=True)
    row = await db.scalar(select(Provider).where(Provider.company_id == company_id))
    if row is None:
        raise provider_not_found()
    return provider_view(row)
