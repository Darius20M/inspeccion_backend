from datetime import datetime, timedelta
from hmac import compare_digest
from secrets import randbelow, token_urlsafe
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import AuthRejected
from app.core.security import check_password, cipher, digest, fingerprint, hash_password, now
from app.integrations.email.client import validate_delivery_settings
from app.modules.auth.models.authentication import AuthChallenge, EmailOutbox
from app.modules.auth.repositories.authentication import (
    audit, clear_limit, close_challenges, is_platform_admin, limit, revoke, user_by_email,
)
from app.modules.users.models.user import User

EMAIL_SUBJECTS = {
    "verify_email": "Verifica tu correo",
    "reset_password": "Recupera tu contraseña",
    "mfa_login": "Confirma tu inicio de sesión",
    "mfa_current": "Autoriza el cambio de seguridad",
    "mfa_new": "Verifica tu nuevo método",
}


def enqueue(
    db: AsyncSession, recipient: str, subject: str, body: str, expires: datetime,
    challenge: AuthChallenge | None = None,
) -> None:
    encrypted = cipher("mail_encryption_key").encrypt(body.encode()).decode()
    db.add(EmailOutbox(
        recipient=recipient, subject=subject, encrypted_body=encrypted, expires_at=expires,
        next_attempt_at=now(), challenge_id=challenge.id if challenge else None,
        code_hash=challenge.code_hash if challenge else None,
    ))


def security_notice(db: AsyncSession, user: User, body: str) -> None:
    settings = get_settings()
    if settings.mail_encryption_key and settings.smtp_host and settings.smtp_from:
        enqueue(db, user.email, "Aviso de seguridad", body, now() + timedelta(days=2))


def new_challenge(
    db: AsyncSession, user: User, purpose: str, method: str, seconds: int, **values
) -> tuple[AuthChallenge, str]:
    token = token_urlsafe(32)
    challenge = AuthChallenge(
        id=uuid4(), user_id=user.id, purpose=purpose, method=method,
        token_hash=digest(token), expires_at=now() + timedelta(seconds=seconds), **values,
    )
    db.add(challenge)
    return challenge, token


def code_fingerprint(challenge: AuthChallenge, code: str) -> str:
    return fingerprint(f"otp:{challenge.id}:{challenge.purpose}:{code}")


async def send_code(db: AsyncSession, user: User, challenge: AuthChallenge, ip: str) -> None:
    if not resend_due(challenge):
        return
    validate_delivery_settings()
    settings = get_settings()
    try:
        await limit(db, "otp_send_ip", ip, settings.otp_ip_limit, 3600)
        await limit(db, "otp_send_email", user.email, settings.otp_email_limit, 3600)
    except AuthRejected as error:
        # A quota failure must leave the current code and security settings intact.
        raise HTTPException(error.status_code, detail=error.detail, headers=error.headers) from None
    code = f"{randbelow(1_000_000):06d}"
    challenge.code_hash = code_fingerprint(challenge, code)
    challenge.sent_at = now()
    await db.flush()
    enqueue(db, user.email, EMAIL_SUBJECTS[challenge.purpose], f"Tu código de CHEQUEALO es {code}.",
            challenge.expires_at, challenge)


def resend_due(challenge: AuthChallenge) -> bool:
    delay = timedelta(seconds=get_settings().otp_resend_seconds)
    return challenge.sent_at is None or challenge.sent_at + delay <= now()


def usable(challenge: AuthChallenge | None) -> bool:
    return bool(challenge and challenge.consumed_at is None and challenge.expires_at > now()
                and challenge.attempts < get_settings().otp_max_attempts)


def matches_email_code(challenge: AuthChallenge, code: str) -> bool:
    return bool(challenge.code_hash and compare_digest(challenge.code_hash, code_fingerprint(challenge, code)))


def consume(challenge: AuthChallenge) -> None:
    challenge.consumed_at = now()
    challenge.code_hash = None
    challenge.pending_totp = None


def failed_proof(challenge: AuthChallenge) -> None:
    challenge.attempts += 1
    if challenge.attempts >= get_settings().otp_max_attempts:
        consume(challenge)
    raise AuthRejected(401, "INVALID_CODE")


async def account_code_allowed(db: AsyncSession, user: User | None, purpose: str) -> bool:
    if not user or not user.active:
        return False
    if purpose == "verify_email":
        return user.email_verified_at is None
    # An inbox alone must not grant control of initial administrator enrollment.
    return user.mfa_method == "totp" or not await is_platform_admin(db, user.id)


async def latest(db: AsyncSession, user: User, purpose: str) -> AuthChallenge | None:
    return await db.scalar(select(AuthChallenge).where(
        AuthChallenge.user_id == user.id, AuthChallenge.purpose == purpose,
        AuthChallenge.consumed_at.is_(None),
    ).order_by(AuthChallenge.expires_at.desc()).limit(1))


async def request_account_code(db: AsyncSession, email: str, purpose: str, ip: str) -> None:
    validate_delivery_settings()
    settings = get_settings()
    await limit(db, "otp_request_email", email, settings.otp_email_limit, 3600)
    user = await user_by_email(db, email, lock=True)
    if not await account_code_allowed(db, user, purpose):
        return
    await send_account_code(db, user, purpose, ip)


async def send_account_code(db: AsyncSession, user: User, purpose: str, ip: str) -> None:
    settings = get_settings()
    previous = await latest(db, user, purpose)
    if previous and not resend_due(previous):
        return
    await close_challenges(db, user.id, purpose)
    challenge, _ = new_challenge(db, user, purpose, "email", settings.otp_minutes * 60)
    await send_code(db, user, challenge, ip)


async def confirm_account_code(
    db: AsyncSession, email: str, purpose: str, code: str, *, password: str,
) -> None:
    settings = get_settings()
    user = await user_by_email(db, email, lock=True)
    await limit(db, "otp_proof_user", email, settings.otp_max_attempts, 900)
    challenge = await latest(db, user, purpose) if await account_code_allowed(db, user, purpose) else None
    if not usable(challenge):
        raise AuthRejected(401, "INVALID_CODE")
    if not matches_email_code(challenge, code):
        failed_proof(challenge)
    if purpose == "verify_email" and not await check_password(password, user.password_hash):
        failed_proof(challenge)
    await clear_limit(db, "otp_proof_user", email)
    consume(challenge)
    if purpose == "verify_email":
        user.email_verified_at = now()
        audit(db, "email_verified", user.id)
    else:
        user.password_hash = await hash_password(password)
        await revoke(db, user.id)
        await close_challenges(db, user.id, "mfa_login", "mfa_current", "mfa_new")
        security_notice(db, user, "Se restableció la contraseña de tu cuenta.")
        audit(db, "password_reset", user.id)


async def named_challenge(db: AsyncSession, token: str, *purposes: str) -> AuthChallenge:
    challenge = await db.scalar(select(AuthChallenge).where(
        AuthChallenge.token_hash == digest(token), AuthChallenge.purpose.in_(purposes),
    ).execution_options(populate_existing=True))
    if not usable(challenge):
        raise HTTPException(401, detail={"code": "INVALID_CHALLENGE"})
    return challenge
