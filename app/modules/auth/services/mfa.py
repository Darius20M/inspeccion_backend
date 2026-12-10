from datetime import timedelta
from hmac import compare_digest
from secrets import token_hex
from uuid import UUID

import pyotp
from fastapi import HTTPException, Request, Response
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import AuthRejected
from app.core.security import check_password, cipher, digest, now
from app.modules.auth.models.authentication import AuthChallenge, RecoveryCode
from app.modules.auth.repositories.authentication import (
    audit, clear_limit, close_challenges, is_platform_admin, limit, locked_user, revoke,
)
from app.modules.auth.schemas.authentication import Factor, Setup
from app.modules.auth.services.authentication import Principal, confirm_current_session, create_session
from app.modules.auth.services.otp import (
    consume, failed_proof, matches_email_code, named_challenge, new_challenge, security_notice, send_code,
)
from app.modules.auth.services.social import complete_social_link
from app.modules.users.models.user import User


async def proof_limits(db: AsyncSession, user: User) -> None:
    settings = get_settings()
    await limit(db, "mfa_proof_user", str(user.id), settings.otp_max_attempts, 900)


def verify_totp(encrypted: str, code: str, last_step: int | None = None) -> int | None:
    seed = cipher("totp_encryption_key").decrypt(encrypted.encode()).decode()
    totp = pyotp.TOTP(seed)
    current_step = int(now().timestamp()) // totp.interval
    for step in (current_step, current_step - 1, current_step + 1):
        if (last_step is None or last_step < step) and compare_digest(totp.generate_otp(step), code):
            return step
    return None


async def prove_current(db: AsyncSession, user: User, challenge: AuthChallenge, proof: Factor) -> None:
    if challenge.method != user.mfa_method:
        raise HTTPException(401, detail={"code": "INVALID_CHALLENGE"})
    if proof.recovery_code:
        record = await db.get(RecoveryCode, (user.id, digest(proof.recovery_code)))
        if record is None:
            failed_proof(challenge)
        await db.delete(record)
    elif user.mfa_method == "totp":
        step = verify_totp(user.totp_secret, proof.code, user.totp_last_step)
        if step is None:
            failed_proof(challenge)
        user.totp_last_step = step
    elif not matches_email_code(challenge, proof.code):
        failed_proof(challenge)
    await clear_limit(db, "mfa_proof_user", str(user.id))


async def login_context(db: AsyncSession, token: str) -> tuple[User, AuthChallenge]:
    challenge = await named_challenge(db, token, "mfa_login")
    user = await locked_user(db, challenge.user_id)
    challenge = await named_challenge(db, token, "mfa_login")
    if not user or not user.active or not user.email_verified_at or user.mfa_method != challenge.method:
        raise HTTPException(401, detail={"code": "INVALID_CHALLENGE"})
    return user, challenge


async def verify_login_mfa(
    db: AsyncSession, token: str, proof: Factor, request: Request, response: Response,
) -> dict:
    user, challenge = await login_context(db, token)
    if challenge.client == "mobile" and request.headers.get("origin"):
        raise HTTPException(403, detail={"code": "INVALID_CLIENT"})
    await proof_limits(db, user)
    await prove_current(db, user, challenge, proof)
    await complete_social_link(db, user, challenge.token_hash)
    consume(challenge)
    return await create_session(db, user, challenge.client, request, response, mfa_verified=True)


async def new_setup_target(
    db: AsyncSession, user: User, session_id: UUID, method: str, seconds: int, ip: str
) -> dict:
    challenge, token = new_challenge(
        db, user, "mfa_new", method, seconds, session_id=session_id, action="set_method", target_method=method,
    )
    result = {"next_action": "verify_new_mfa", "method": method, "setup_token": token}
    if method == "totp":
        seed = pyotp.random_base32()
        challenge.pending_totp = cipher("totp_encryption_key").encrypt(seed.encode()).decode()
        result["provisioning_uri"] = pyotp.TOTP(seed).provisioning_uri(
            name=user.email, issuer_name=get_settings().totp_issuer,
        )
    else:
        await send_code(db, user, challenge, ip)
    return result


async def check_platform_factor(db: AsyncSession, user: User, action: str, method: str | None) -> None:
    if action == "disable" or (action == "set_method" and method != "totp"):
        if await is_platform_admin(db, user.id):
            raise HTTPException(403, detail={"code": "PLATFORM_TOTP_REQUIRED"})


async def start_setup(db: AsyncSession, identity: Principal, data: Setup, ip: str) -> dict:
    user = await confirm_current_session(db, identity)
    settings = get_settings()
    await limit(db, "mfa_setup_user", str(user.id), settings.otp_email_limit, 3600)
    if not await check_password(data.current_password, user.password_hash):
        raise AuthRejected(401, "INVALID_CREDENTIALS")
    if not user.mfa_method and data.action != "set_method":
        raise HTTPException(409, detail={"code": "MFA_NOT_ENABLED"})
    await check_platform_factor(db, user, data.action, data.method)
    await close_challenges(db, user.id, "mfa_current", "mfa_new")
    if user.mfa_method is None:
        return await new_setup_target(db, user, identity.session.id, data.method, settings.mfa_setup_seconds, ip)
    challenge, token = new_challenge(
        db, user, "mfa_current", user.mfa_method, settings.mfa_setup_seconds,
        session_id=identity.session.id, action=data.action, target_method=data.method,
    )
    if challenge.method == "email":
        await send_code(db, user, challenge, ip)
    return {"next_action": "verify_current_mfa", "method": challenge.method, "setup_token": token}


async def setup_context(
    db: AsyncSession, identity: Principal, token: str, *purposes: str,
) -> tuple[User, AuthChallenge]:
    user = await confirm_current_session(db, identity)
    challenge = await named_challenge(db, token, *purposes)
    if challenge.user_id != user.id or challenge.session_id != identity.session.id:
        raise HTTPException(401, detail={"code": "INVALID_CHALLENGE"})
    return user, challenge


async def finalize_setup(
    db: AsyncSession, user: User, challenge: AuthChallenge, action: str, *, step: int | None = None,
) -> dict:
    if action == "disable":
        user.mfa_method = None
        user.totp_secret = None
        user.totp_last_step = None
    elif action == "set_method":
        user.mfa_method = challenge.method
        user.totp_secret = challenge.pending_totp if challenge.method == "totp" else None
        user.totp_last_step = step

    await db.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user.id))
    result = {"next_action": "login", "mfa": {"enabled": user.mfa_method is not None, "method": user.mfa_method}}
    if user.mfa_method:
        recovery = [token_hex(16) for _ in range(10)]
        db.add_all([RecoveryCode(user_id=user.id, code_hash=digest(code)) for code in recovery])
        result["recovery_codes"] = recovery
    consume(challenge)
    await revoke(db, user.id)
    await close_challenges(db, user.id, "mfa_login", "mfa_current", "mfa_new")
    security_notice(db, user, "Se actualizó la configuración de seguridad de tu cuenta.")
    audit(db, f"mfa_{action}", user.id)
    return result


async def authorize_setup(
    db: AsyncSession, identity: Principal, token: str, proof: Factor, ip: str,
) -> dict:
    user, challenge = await setup_context(db, identity, token, "mfa_current")
    await check_platform_factor(db, user, challenge.action, challenge.target_method)
    await proof_limits(db, user)
    await prove_current(db, user, challenge, proof)
    if challenge.action != "set_method":
        return await finalize_setup(db, user, challenge, challenge.action)
    seconds = max(1, int((challenge.expires_at - now()).total_seconds()))
    consume(challenge)
    return await new_setup_target(db, user, identity.session.id, challenge.target_method, seconds, ip)


async def confirm_setup(
    db: AsyncSession, identity: Principal, token: str, code: str,
) -> dict:
    user, challenge = await setup_context(db, identity, token, "mfa_new")
    await check_platform_factor(db, user, "set_method", challenge.method)
    await proof_limits(db, user)
    step = None
    if challenge.method == "totp":
        step = verify_totp(challenge.pending_totp, code)
        if step is None:
            failed_proof(challenge)
    elif not matches_email_code(challenge, code):
        failed_proof(challenge)
    await clear_limit(db, "mfa_proof_user", str(user.id))
    return await finalize_setup(db, user, challenge, "set_method", step=step)


async def resend_factor(db: AsyncSession, user: User, challenge: AuthChallenge, ip: str) -> None:
    if challenge.method != "email":
        raise HTTPException(409, detail={"code": "RESEND_NOT_AVAILABLE"})
    await send_code(db, user, challenge, ip)
