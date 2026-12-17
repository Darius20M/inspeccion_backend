from dataclasses import dataclass
from datetime import timedelta
from hmac import compare_digest
from secrets import token_urlsafe
from uuid import UUID

from fastapi import HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import AuthRejected
from app.core.security import check_password, digest, hash_password, issue_access_token, now, read_access_token, secret
from app.integrations.email.client import validate_delivery_settings
from app.modules.auth.models.authentication import AuthSession, RefreshToken
from app.modules.auth.repositories.authentication import (
    audit, close_challenges, limit, locked_user, login_budget, record_login_failure, revoke, user_by_email,
)
from app.modules.auth.schemas.authentication import Register
from app.modules.auth.services.otp import new_challenge, security_notice, send_account_code, send_code
from app.modules.auth.services.legal import record_consent, registration_consent
from app.modules.companies.models.company import Company
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.memberships.models.membership import CompanyMembership
from app.modules.users.models.user import User, UserRole
from app.modules.users.phone import reject_legacy_phone_conflict

COOKIE_PATH = "/api/v1/auth"


@dataclass
class Principal:
    user: User
    session: AuthSession


def unauthorized() -> HTTPException:
    return HTTPException(401, detail={"code": "INVALID_SESSION"}, headers={"WWW-Authenticate": "Bearer"})


def request_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


async def evaluator_application(db: AsyncSession, user: User) -> EvaluatorProfile:
    profile = await db.get(EvaluatorProfile, user.id)
    if profile is None:
        profile = EvaluatorProfile(user_id=user.id, status="pending")
        db.add(profile)
    role = await db.get(UserRole, (user.id, "EVALUATOR"))
    if role is None:
        status = "active" if profile.status == "approved" else profile.status
        db.add(UserRole(user_id=user.id, role="EVALUATOR", status=status))
        audit(db, "evaluator_requested", user.id)
    elif role.status == "rejected" and profile.status == "rejected":
        profile.status = role.status = "pending"
        audit(db, "evaluator_requested", user.id)
    return profile


async def register(db: AsyncSession, data: Register, ip: str) -> None:
    validate_delivery_settings()
    email = str(data.email).casefold()
    password = await hash_password(data.password1)
    consent = await registration_consent(db, data.legal_version)
    if await user_by_email(db, email):
        return
    await reject_legacy_phone_conflict(db, data.phone)
    stmt = insert(User).values(full_name=data.full_name, email=email, phone=data.phone, password_hash=password)
    user_id = await db.scalar(stmt.on_conflict_do_nothing().returning(User.id))
    if user_id is None:
        if await user_by_email(db, email):
            return
        raise HTTPException(409, detail={"code": "PHONE_ALREADY_USED"})
    user = await db.get(User, user_id)
    if data.account_type == "company":
        company = Company(**data.company.model_dump())
        db.add(company)
        await db.flush()
        db.add(CompanyMembership(company_id=company.id, user_id=user.id, role="OWNER", active=True))
    elif data.account_type == "customer":
        db.add(UserRole(user_id=user.id, role="CUSTOMER", status="active"))
    else:
        evaluator = await evaluator_application(db, user)
        evaluator.verification_required = True
    audit(db, "account_registered", user.id)
    record_consent(db, user.id, consent)
    await send_account_code(db, user, "verify_email", ip)


async def authenticate(db: AsyncSession, email: str, password: str) -> User:
    budget = await login_budget(db, email)
    user = await user_by_email(db, email, lock=True)
    if not await check_password(password, user.password_hash if user else None) or not user.active:
        record_login_failure(budget)
        audit(db, "login_rejected", user.id if user else None)
        raise AuthRejected(401, "INVALID_CREDENTIALS")
    await db.delete(budget)
    if user.email_verified_at is None:
        raise AuthRejected(403, "EMAIL_NOT_VERIFIED")
    return user


async def login_challenge(db: AsyncSession, user: User, client: str, ip: str) -> dict:
    settings = get_settings()
    await limit(db, "mfa_start_user", str(user.id), settings.otp_email_limit, 900)
    await close_challenges(db, user.id, "mfa_login")
    challenge, token = new_challenge(
        db, user, "mfa_login", user.mfa_method, settings.mfa_challenge_seconds, client=client
    )
    if user.mfa_method == "email":
        await send_code(db, user, challenge, ip)
    return {
        "next_action": "verify_login_otp" if user.mfa_method == "email" else "verify_mfa",
        "challenge_token": token, "method": user.mfa_method,
        "expires_in": settings.mfa_challenge_seconds,
        "resend_after": settings.otp_resend_seconds if user.mfa_method == "email" else 0,
    }


def cookie_names() -> tuple[str, str]:
    environment = get_settings().app_env
    return f"inspeccion_refresh_{environment}", f"inspeccion_csrf_{environment}"


def delete_cookies(response: Response) -> None:
    for name in cookie_names():
        response.delete_cookie(name, path=COOKIE_PATH, secure=True,
                               httponly=name == cookie_names()[0], samesite="strict")


def mint_tokens(db: AsyncSession, session: AuthSession, response: Response) -> dict:
    jwt, access_seconds = issue_access_token(session.user_id, session.id, session.expires_at)
    session.access_hash = digest(jwt)
    session.last_used_at = now()
    refresh = token_urlsafe(48)
    csrf = token_urlsafe(32) if session.client == "web" else None
    db.add(RefreshToken(token_hash=digest(refresh), session_id=session.id, csrf_hash=digest(csrf) if csrf else None))
    response.headers["Cache-Control"] = "no-store"
    tokens = {"access_token": jwt, "token_type": "bearer", "expires_in": access_seconds}
    if session.client == "mobile":
        tokens["refresh_token"] = refresh
    else:
        max_age = int((session.expires_at - now()).total_seconds())
        refresh_cookie, csrf_cookie = cookie_names()
        cookie_options = {"max_age": max_age, "path": COOKIE_PATH, "samesite": "strict", "secure": True}
        response.set_cookie(refresh_cookie, refresh, httponly=True, **cookie_options)
        response.set_cookie(csrf_cookie, csrf, httponly=False, **cookie_options)
        tokens["csrf_token"] = csrf
    return tokens


async def create_session(
    db: AsyncSession, user: User, client: str, request: Request, response: Response, *, mfa_verified: bool
) -> dict:
    timestamp = now()
    session = AuthSession(
        user_id=user.id, client=client, user_agent=request.headers.get("user-agent", "")[:255],
        mfa_verified=mfa_verified, created_at=timestamp, last_used_at=timestamp,
        expires_at=timestamp + timedelta(days=get_settings().session_days),
    )
    db.add(session)
    await db.flush()
    audit(db, "login", user.id)
    return mint_tokens(db, session, response)


def active_session(session: AuthSession | None, user: User | None) -> bool:
    return bool(session and user and user.active and user.email_verified_at
                and session.user_id == user.id and not session.revoked_at and session.expires_at > now())


async def principal(db: AsyncSession, token: str) -> Principal:
    user_id, session_id = read_access_token(token)
    session = await db.get(AuthSession, session_id)
    user = await db.get(User, user_id)
    if not active_session(session, user) or not session.access_hash or not compare_digest(session.access_hash, digest(token)):
        raise unauthorized()
    return Principal(user, session)


async def confirm_current_session(db: AsyncSession, identity: Principal) -> User:
    user = await locked_user(db, identity.user.id)
    # Refresh the session after obtaining the user lock. Requests that raced with
    # a reset, logout or token refresh cannot mutate account security.
    previous_hash = identity.session.access_hash
    session = await db.get(AuthSession, identity.session.id, populate_existing=True)
    if not active_session(session, user) or session.access_hash != previous_hash:
        raise unauthorized()
    return user


async def refresh_session(
    db: AsyncSession, request: Request, response: Response, supplied_token: str | None
) -> dict:
    refresh_cookie, _ = cookie_names()
    cookie_token = request.cookies.get(refresh_cookie)
    raw = supplied_token or cookie_token
    if not raw or len(raw) > 160 or (supplied_token and (cookie_token or request.headers.get("origin"))):
        raise unauthorized()
    key = digest(raw)
    user_id = await db.scalar(select(AuthSession.user_id).join(
        RefreshToken, RefreshToken.session_id == AuthSession.id,
    ).where(RefreshToken.token_hash == key))
    if user_id is None:
        raise unauthorized()
    user = await locked_user(db, user_id)
    record = await db.get(RefreshToken, key, populate_existing=True)
    if record is None:
        raise unauthorized()
    session = await db.get(AuthSession, record.session_id, populate_existing=True)
    if not active_session(session, user) or (session.client == "mobile") != bool(supplied_token):
        raise unauthorized()
    if session.client == "web":
        csrf = request.headers.get("x-csrf-token", "")
        if not csrf or not record.csrf_hash or not compare_digest(record.csrf_hash, digest(csrf)):
            raise HTTPException(403, detail={"code": "INVALID_CSRF"})
    if record.consumed_at is not None:
        await revoke(db, user.id, only_id=session.id)
        audit(db, "refresh_reused", user.id)
        raise AuthRejected(401, "INVALID_SESSION")
    if session.expires_at - now() < timedelta(seconds=1):
        raise unauthorized()
    await limit(db, "refresh_session", str(session.id), get_settings().refresh_session_limit, 900)
    record.consumed_at = now()
    return mint_tokens(db, session, response)


async def change_password(db: AsyncSession, identity: Principal, current: str, new: str) -> None:
    user = await confirm_current_session(db, identity)
    settings = get_settings()
    await limit(db, "password_change_user", str(user.id), settings.login_email_limit, 900)
    if not await check_password(current, user.password_hash):
        raise AuthRejected(401, "INVALID_CREDENTIALS")
    user.password_hash = await hash_password(new)
    await revoke(db, user.id)
    await close_challenges(db, user.id)
    security_notice(db, user, "Se cambió la contraseña de tu cuenta.")
    audit(db, "password_changed", user.id)
