from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.repositories.authentication import audit
from app.modules.companies.services.company import company_access
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.markets.models.market import Market
from app.modules.providers.models.provider import Provider
from app.modules.providers.repositories.provider import published_providers
from app.modules.providers.schemas.provider import IndependentProviderView, ProviderInput, ProviderView
from app.modules.users.models.user import UserRole
from app.roles.evaluator.models import SearchPresence


def provider_not_found() -> HTTPException:
    return HTTPException(404, detail={"code": "PROVIDER_NOT_FOUND"})


def provider_view(row: Provider) -> ProviderView:
    return ProviderView(id=row.id, market_id=row.market_id, display_name=row.display_name,
                        active=row.active, kind="company" if row.company_id else "independent")


def independent_provider_view(row: Provider) -> IndependentProviderView:
    return IndependentProviderView(**provider_view(row).model_dump(), accept_any_request=row.accept_any_request)


async def require_independent(db: AsyncSession, user_id: UUID) -> None:
    profile = await db.get(EvaluatorProfile, user_id)
    role = await db.get(UserRole, (user_id, "EVALUATOR"))
    if not profile or profile.status != "approved" or not role or role.status != "active":
        raise HTTPException(403, detail={"code": "APPROVED_EVALUATOR_REQUIRED"})


async def upsert_provider(
    db: AsyncSession, actor_id: UUID, data: ProviderInput, company_id: UUID | None = None,
    *, accept_any_request: bool | None = None,
) -> Provider:
    if company_id:
        company, _ = await company_access(db, company_id, actor_id, permission="business", lock=True)
        predicate = Provider.company_id == company_id
    else:
        await require_independent(db, actor_id)
        company = None
        predicate = Provider.evaluator_id == actor_id
    market = await db.get(Market, data.market_id)
    if not market or not market.active:
        raise HTTPException(404, detail={"code": "MARKET_NOT_FOUND"})
    if company and company.country_code != market.country_code:
        raise HTTPException(422, detail={"code": "MARKET_COUNTRY_MISMATCH"})
    row = await db.scalar(select(Provider).where(predicate).with_for_update())
    if row is None:
        row = Provider(market_id=market.id, company_id=company_id, evaluator_id=None if company_id else actor_id,
                       display_name=data.display_name, active=data.active)
        db.add(row)
        await db.flush()
    else:
        if row.market_id != market.id:
            raise HTTPException(409, detail={"code": "PROVIDER_MARKET_IMMUTABLE"})
        row.display_name = data.display_name
        row.active = data.active
    if not company_id and accept_any_request is not None and row.accept_any_request != accept_any_request:
        row.accept_any_request = accept_any_request
        await db.execute(text("SELECT pg_notify('evaluator_realtime', 'refresh')"))
    if not data.active and row.evaluator_id:
        stopped = await db.execute(update(SearchPresence).where(
            SearchPresence.user_id == row.evaluator_id, SearchPresence.active.is_(True),
        ).values(active=False))
        if stopped.rowcount:
            await db.execute(text("SELECT pg_notify('evaluator_realtime', 'refresh')"))
    audit(db, "provider_updated", actor_id, row.id)
    return row


async def manage_provider(db: AsyncSession, provider_id: UUID, actor_id: UUID, *, lock: bool = False) -> Provider:
    row = await db.get(Provider, provider_id)
    if row is None:
        raise provider_not_found()
    if row.company_id:
        await company_access(db, row.company_id, actor_id, permission="business", lock=lock)
    elif row.evaluator_id == actor_id:
        await require_independent(db, actor_id)
    else:
        raise provider_not_found()
    if lock:
        row = await db.get(Provider, provider_id, with_for_update=True, populate_existing=True)
    return row


async def get_public_provider(db: AsyncSession, provider_id: UUID) -> Provider:
    row = await db.scalar(published_providers().where(Provider.id == provider_id))
    if row is None:
        raise provider_not_found()
    return row
