from uuid import UUID

from sqlalchemy import and_, exists, or_, select

from app.modules.companies.models.company import Company
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.markets.models.market import Market
from app.modules.providers.models.provider import Provider
from app.modules.providers.schemas.provider import ProviderKind
from app.modules.users.models.user import User, UserRole


def published_providers():
    eligible_independent = exists(
        select(User.id).join(EvaluatorProfile, EvaluatorProfile.user_id == User.id)
        .join(UserRole, and_(UserRole.user_id == User.id, UserRole.role == "EVALUATOR"))
        .where(User.id == Provider.evaluator_id, User.active.is_(True), User.email_verified_at.is_not(None),
               EvaluatorProfile.status == "approved", UserRole.status == "active")
    )
    eligible_company = exists(select(Company.id).where(Company.id == Provider.company_id,
                                                       Company.status == "approved"))
    return select(Provider).join(Market, Market.id == Provider.market_id).where(
        Provider.active.is_(True), Market.active.is_(True), or_(eligible_independent, eligible_company),
    )


def provider_directory_query(market_id: UUID, term: str, kind: ProviderKind | None, after: UUID | None):
    query = published_providers().where(Provider.market_id == market_id)
    if name := term.strip():
        query = query.where(Provider.display_name.icontains(name, autoescape=True))
    if kind is not None:
        query = query.where(Provider.company_id.is_not(None) if kind == "company" else Provider.evaluator_id.is_not(None))
    if after:
        query = query.where(Provider.id > after)
    return query.order_by(Provider.id)
