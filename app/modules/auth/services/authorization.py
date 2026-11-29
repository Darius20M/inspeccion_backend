from hmac import compare_digest
from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select

from app.api.dependencies import Database
from app.core.config import get_settings
from app.core.security import secret
from app.modules.auth.services.authentication import Principal, principal, unauthorized
from app.modules.companies.models.company import Company
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.memberships.models.membership import CompanyMembership
from app.modules.users.models.user import UserRole

app_key_header = APIKeyHeader(name="app-key", auto_error=False)
bearer = HTTPBearer(auto_error=False)


async def require_app_key(request: Request, response: Response, supplied: Annotated[str | None, Depends(app_key_header)]) -> None:
    if not supplied or not compare_digest(supplied.encode(), secret("app_key").encode()):
        raise HTTPException(401, detail={"code": "INVALID_APP_KEY"})
    response.headers["Cache-Control"] = "no-store"
    origin = request.headers.get("origin")
    if origin and origin not in get_settings().auth_allowed_origins:
        raise HTTPException(403, detail={"code": "ORIGIN_NOT_ALLOWED"})


async def authenticate_bearer(
    db: Database, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Principal:
    if credentials is None or len(credentials.credentials) > 4096:
        raise unauthorized()
    return await principal(db, credentials.credentials)


CurrentUser = Annotated[Principal, Depends(authenticate_bearer)]


async def require_platform_admin(db: Database, identity: CurrentUser) -> Principal:
    role = await db.get(UserRole, (identity.user.id, "PLATFORM_ADMIN"))
    if not role or role.status != "active":
        raise HTTPException(403, detail={"code": "PLATFORM_ADMIN_REQUIRED"})
    if identity.session.client != "web" or not identity.session.mfa_verified or not identity.user.mfa_method:
        raise HTTPException(403, detail={"code": "PLATFORM_MFA_REQUIRED"})
    return identity


PlatformAdmin = Annotated[Principal, Depends(require_platform_admin)]


async def profile(db: Database, identity: Principal) -> dict:
    user = identity.user
    roles = (await db.scalars(select(UserRole).where(UserRole.user_id == user.id).order_by(UserRole.role))).all()
    memberships = (await db.execute(
        select(CompanyMembership, Company.status).join(Company)
        .where(CompanyMembership.user_id == user.id).order_by(CompanyMembership.company_id)
    )).all()
    evaluator = await db.get(EvaluatorProfile, user.id)
    return {
        "id": user.id, "full_name": user.full_name, "email": user.email,
        "email_verified_at": user.email_verified_at,
        "roles": [{"role": role.role, "status": role.status} for role in roles],
        "evaluator_status": evaluator.status if evaluator else None,
        "memberships": [{"company_id": member.company_id, "role": member.role, "active": member.active,
                         "company_status": status} for member, status in memberships],
        "mfa": {"enabled": user.mfa_method is not None, "method": user.mfa_method},
    }
