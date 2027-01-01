"""Lo que le falta a una empresa nueva para empezar a recibir citas."""
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.centers.models.center import Center
from app.modules.companies.models.company import Company
from app.modules.companies.models.workspace import CompanyPayoutAccount
from app.modules.companies.schemas.team_pay import CompanySetup
from app.modules.companies.services.company import company_access
from app.modules.eligibility.models.coverage import HomeCoverage
from app.modules.pricing.models.rate import ProviderRate, RateVersion
from app.modules.requests.repositories.company_payments import provider_market


async def company_setup(db: AsyncSession, company_id: UUID) -> CompanySetup:
    provider_id, _, currency = await provider_market(db, company_id)
    company = await db.get_one(Company, company_id)
    prices, lowest, meters, address = 0, None, None, None
    if provider_id:
        prices, lowest = (await db.execute(
            select(func.count(), func.min(RateVersion.base_minor)).select_from(ProviderRate)
            .join(RateVersion, (RateVersion.rate_id == ProviderRate.id) & (RateVersion.version == ProviderRate.current_version))
            .where(ProviderRate.provider_id == provider_id, RateVersion.active.is_(True)))).one()
        meters = await db.scalar(select(HomeCoverage.max_drive_meters).where(HomeCoverage.provider_id == provider_id))
        address = await db.scalar(select(Center.address).where(Center.provider_id == provider_id, Center.active.is_(True)).order_by(Center.id).limit(1))
    return CompanySetup(prices=prices, lowest_minor=lowest, currency=currency, zone_km=round(meters / 1000) if meters else None, center_address=address,
                        home_only=company.home_only, bank=await db.get(CompanyPayoutAccount, company_id) is not None)


async def save_setup(db: AsyncSession, company_id: UUID, actor_id: UUID, home_only: bool) -> None:
    company, _ = await company_access(db, company_id, actor_id, permission="business", lock=True)
    company.home_only = home_only
