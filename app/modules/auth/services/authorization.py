from hmac import compare_digest
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request, Response
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import dependencies
from app.api.dependencies import Database
from app.core.config import get_settings
from app.core.security import secret
from app.modules.auth.repositories.authentication import is_platform_admin, limit
from app.modules.auth.services.staff import allowed
from app.modules.auth.services.authentication import (
    Principal,
    principal,
    request_ip,
    unauthorized,
)
from app.modules.companies.models.company import Company
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.memberships.models.membership import CompanyMembership
from app.modules.memberships.permissions import granted
from app.modules.users.models.user import UserRole

app_key_header = APIKeyHeader(name="app-key", auto_error=False)
bearer = HTTPBearer(auto_error=False)

OTP_REQUESTS = {"email_request", "reset_request"}
OTP_PROOFS = {"email_confirm", "reset_confirm"}
MFA_PROOFS = {"verify_mfa", "recover_mfa", "authorize_mfa", "confirm_mfa"}
MFA_SETUP = {"setup_mfa", "resend_setup", "resend_mfa", "cancel_setup"}


async def require_app_key(request: Request, response: Response, supplied: Annotated[str | None, Depends(app_key_header)]) -> None:
    if not supplied or not compare_digest(supplied.encode(), secret("app_key").encode()):
        raise HTTPException(401, detail={"code": "INVALID_APP_KEY"})
    response.headers["Cache-Control"] = "no-store"
    origin = request.headers.get("origin")
    if origin and origin not in get_settings().auth_allowed_origins:
        raise HTTPException(403, detail={"code": "ORIGIN_NOT_ALLOWED"})


async def auth_ip_budget(
    request: Request, _: Annotated[None, Depends(require_app_key)],
) -> None:
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return
    settings = get_settings()
    name = request.scope["route"].name
    if name in {"customer_realtime_ticket", "realtime_ticket"}:
        # People behind the same network reconnect at once; issue_ticket limits each account instead.
        return
    scope, quota, window = "auth_write_ip", settings.auth_write_ip_limit, 900
    if name == "login":
        scope, quota, window = "login_ip", settings.login_ip_limit, settings.login_window_seconds
    elif name == "registration":
        scope, quota, window = "register_ip", settings.otp_ip_limit, 3600
    elif name in OTP_REQUESTS:
        scope, quota, window = "otp_request_ip", settings.otp_ip_limit, 3600
    elif name in OTP_PROOFS:
        scope, quota = "otp_proof_ip", settings.otp_ip_limit
    elif name in MFA_PROOFS:
        scope, quota = "mfa_proof_ip", settings.otp_ip_limit
    elif name in MFA_SETUP:
        scope, quota, window = "mfa_setup_ip", settings.otp_ip_limit, 3600
    elif name == "refresh":
        scope, quota = "refresh_ip", settings.refresh_ip_limit
    elif name == "password_change":
        scope, quota = "password_change_ip", settings.login_ip_limit
    elif name == "cancel_order":
        scope = "card_payment_cancel_ip"
    elif name in {"quote_inspection", "preview_proposal", "preview_checkout"}:
        scope, quota = "quote_ip", settings.quote_ip_limit
    elif name == "list_provider_slots":
        scope, quota = "checkout_slots_ip", settings.quote_ip_limit
    elif name in {"estimate_inspection", "base_estimate", "find_checkout_alternatives"}:
        scope, quota = "estimate_ip", settings.estimate_ip_limit

    # Use a short transaction so a later invalid credential, token or payload
    # consumes its budget without holding the IP counter during hashing.
    async with AsyncSession(dependencies.get_engine()) as db, db.begin():
        await limit(db, scope, request_ip(request), quota, window)


async def authenticate_bearer(
    db: Database, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Principal:
    if credentials is None or len(credentials.credentials) > 4096:
        raise unauthorized()
    return await principal(db, credentials.credentials)


CurrentUser = Annotated[Principal, Depends(authenticate_bearer)]


def is_private_admin(user_id: UUID) -> bool:
    return get_settings().private_admin_user_id == user_id


def is_private_admin_gateway(request: Request) -> bool:
    key = get_settings().private_admin_gateway_key
    supplied = request.headers.get("x-revvy-admin-gateway", "")
    return key is not None and compare_digest(supplied.encode(), key.get_secret_value().encode())


async def staff_areas(db: AsyncSession, user_id: UUID) -> list[str] | None:
    """The areas of an administrator, or null for somebody with full access."""
    if is_private_admin(user_id):
        return None
    role = await db.get(UserRole, (user_id, "PLATFORM_ADMIN"))
    return role.areas if role else []


async def require_platform_admin(db: Database, identity: CurrentUser, request: Request) -> Principal:
    if not await is_platform_admin(db, identity.user.id):
        raise HTTPException(403, detail={"code": "PLATFORM_ADMIN_REQUIRED"})
    if identity.session.client == "web" and is_private_admin(identity.user.id):
        if not is_private_admin_gateway(request):
            raise HTTPException(403, detail={"code": "PRIVATE_ADMIN_GATEWAY_REQUIRED"})
    elif identity.session.client != "web" or not identity.session.mfa_verified or identity.user.mfa_method != "totp":
        raise HTTPException(403, detail={"code": "PLATFORM_TOTP_REQUIRED"})
    if not allowed(request.method, request.url.path, await staff_areas(db, identity.user.id)):
        raise HTTPException(403, detail={"code": "ADMIN_AREA_REQUIRED"})
    return identity


PlatformAdmin = Annotated[Principal, Depends(require_platform_admin)]


async def profile(db: Database, identity: Principal) -> dict:
    user = identity.user
    roles_query = select(UserRole).where(UserRole.user_id == user.id).order_by(UserRole.role)
    if identity.session.client == "mobile":
        roles_query = roles_query.where(UserRole.role != "PLATFORM_ADMIN")
    roles = (await db.scalars(roles_query)).all()
    memberships = (await db.execute(
        select(CompanyMembership, Company.status).join(Company)
        .where(CompanyMembership.user_id == user.id).order_by(CompanyMembership.company_id)
    )).all()
    evaluator = await db.get(EvaluatorProfile, user.id)
    return {
        "id": user.id, "full_name": user.full_name, "email": user.email, "phone": user.phone,
        "email_verified_at": user.email_verified_at,
        "roles": [{"role": role.role, "status": role.status} for role in roles],
        "evaluator_status": evaluator.status if evaluator else None,
        "evaluator_verification_required": bool(evaluator and evaluator.verification_required),
        "memberships": [{"company_id": member.company_id, "role": member.role, "active": member.active,
                         "company_status": status, "permissions": granted(member)} for member, status in memberships],
        "mfa": {"enabled": user.mfa_method is not None, "method": user.mfa_method},
    }
