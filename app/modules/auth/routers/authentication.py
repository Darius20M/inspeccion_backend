from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select

from app.api.dependencies import Database
from app.core.security import now
from app.modules.auth.models.authentication import AuthSession
from app.modules.auth.repositories.authentication import (
    audit, close_challenges, is_approved_evaluator, is_platform_admin, revoke,
)
from app.modules.auth.schemas.authentication import (
    ChangePassword, ChallengeProof, ChallengeToken, DeleteAccount, EmailInput, Factor, Login, MfaChallenge,
    MfaSetupComplete, MfaSetupProgress, Profile, RecoveryProof, Refresh, Register, ResetPassword,
    Setup, SetupAuthorization, SetupProof, SetupToken, Tokens, VerifyEmail,
)
from app.modules.auth.services import mfa, otp
from app.modules.auth.services.account_deletion import delete_customer_account
from app.modules.auth.services.authentication import (
    authenticate, change_password, confirm_current_session, create_session, delete_cookies,
    evaluator_application, login_challenge, refresh_session, register, request_ip,
)
from app.modules.auth.services.authorization import (
    CurrentUser, auth_ip_budget, is_private_admin, is_private_admin_gateway, profile,
)
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.users.models.user import UserRole

auth = APIRouter(prefix="/auth", tags=["auth"], dependencies=[Depends(auth_ip_budget)])
me = APIRouter(prefix="/me", tags=["identity"], dependencies=[Depends(auth_ip_budget)])


@auth.post("/register", status_code=202)
async def registration(data: Register, request: Request, db: Database):
    await register(db, data, request_ip(request))
    return {"next_action": "verify_email"}


@auth.post("/email-verification/request", status_code=202)
@auth.post("/email-verification/resend", status_code=202)
async def email_request(data: EmailInput, request: Request, db: Database):
    await otp.request_account_code(db, str(data.email).casefold(), "verify_email", request_ip(request))
    return {"next_action": "verify_email"}


@auth.post("/email-verification/confirm")
async def email_confirm(data: VerifyEmail, db: Database):
    await otp.confirm_account_code(
        db, str(data.email).casefold(), "verify_email", data.code, password=data.password,
    )
    return {"next_action": "login"}


@auth.post("/password-reset/request", status_code=202)
@auth.post("/password-reset/resend", status_code=202)
async def reset_request(data: EmailInput, request: Request, db: Database):
    await otp.request_account_code(db, str(data.email).casefold(), "reset_password", request_ip(request))
    return {"next_action": "verify_reset_code"}


@auth.post("/password-reset/confirm")
async def reset_confirm(data: ResetPassword, db: Database):
    await otp.confirm_account_code(
        db, str(data.email).casefold(), "reset_password", data.code,
        password=data.password1,
    )
    return {"next_action": "login"}


@auth.post("/login", response_model=Tokens | MfaChallenge, response_model_exclude_none=True)
async def login(data: Login, request: Request, response: Response, db: Database):
    if data.client == "mobile" and request.headers.get("origin"):
        raise HTTPException(403, detail={"code": "INVALID_CLIENT"})
    user = await authenticate(db, str(data.email).casefold(), data.password)
    if await is_platform_admin(db, user.id):
        if is_private_admin(user.id):
            if data.client == "web" and not is_private_admin_gateway(request):
                raise HTTPException(403, detail={"code": "PRIVATE_ADMIN_GATEWAY_REQUIRED"})
        elif data.client == "mobile" and not await is_approved_evaluator(db, user.id):
            raise HTTPException(403, detail={"code": "PLATFORM_WEB_REQUIRED"})
    if user.mfa_method:
        return await login_challenge(db, user, data.client, request_ip(request))
    return await create_session(db, user, data.client, request, response, mfa_verified=False)


@auth.post("/refresh", response_model=Tokens, response_model_exclude_none=True)
async def refresh(request: Request, response: Response, db: Database, data: Refresh | None = None):
    return await refresh_session(db, request, response, data.refresh_token if data else None)


@auth.get("/me", response_model=Profile)
@me.get("", response_model=Profile)
async def read_me(db: Database, identity: CurrentUser):
    return await profile(db, identity)


@me.post("/evaluator-application")
async def apply_evaluator(db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    result = await evaluator_application(db, user)
    return {"status": result.status}


@me.post("/customer-profile")
async def create_customer_profile(db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    role = await db.get(UserRole, (user.id, "CUSTOMER"))
    if role is None:
        evaluator = await db.get(EvaluatorProfile, user.id)
        if evaluator and evaluator.verification_required and evaluator.status != "approved":
            raise HTTPException(403, detail={"code": "EVALUATOR_VERIFICATION_REQUIRED"})
        role = UserRole(user_id=user.id, role="CUSTOMER", status="active")
        db.add(role)
        audit(db, "customer_profile_created", user.id)
    return {"status": role.status}


@auth.get("/sessions")
async def sessions(db: Database, identity: CurrentUser):
    rows = (await db.scalars(select(AuthSession).where(
        AuthSession.user_id == identity.user.id, AuthSession.revoked_at.is_(None),
        AuthSession.expires_at > now(),
    ).order_by(AuthSession.created_at.desc()).limit(100))).all()
    return [{"id": row.id, "is_current": row.id == identity.session.id, "client": row.client,
             "user_agent": row.user_agent, "created_at": row.created_at,
             "last_used_at": row.last_used_at, "expires_at": row.expires_at} for row in rows]


@auth.post("/logout", status_code=204)
async def logout(response: Response, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    await revoke(db, user.id, only_id=identity.session.id)
    audit(db, "logout", user.id)
    delete_cookies(response)


@auth.post("/logout-others", status_code=204)
async def logout_others(db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    await revoke(db, user.id, except_id=identity.session.id)
    audit(db, "logout_others", user.id)


@auth.post("/logout-all", status_code=204)
async def logout_all(response: Response, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    await revoke(db, user.id)
    await close_challenges(db, user.id, "mfa_login", "mfa_current", "mfa_new")
    audit(db, "logout_all", user.id)
    delete_cookies(response)


@auth.delete("/sessions/{session_id}", status_code=204)
async def revoke_one(session_id: UUID, response: Response, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    session = await db.get(AuthSession, session_id)
    if not session or session.user_id != user.id:
        raise HTTPException(404, detail={"code": "SESSION_NOT_FOUND"})
    await revoke(db, user.id, only_id=session_id)
    audit(db, "session_revoked", user.id)
    if session_id == identity.session.id:
        delete_cookies(response)


@auth.post("/change-password")
async def password_change(data: ChangePassword, response: Response, db: Database,
                          identity: CurrentUser):
    await change_password(db, identity, data.current_password, data.password1)
    delete_cookies(response)
    return {"next_action": "login"}


@auth.post("/delete-account", status_code=204)
async def account_delete(data: DeleteAccount, response: Response, db: Database, identity: CurrentUser):
    await delete_customer_account(db, identity, data.password)
    delete_cookies(response)


@auth.post("/mfa/verify", response_model=Tokens, response_model_exclude_none=True)
@auth.post("/2fa/verify", include_in_schema=False)
async def verify_mfa(data: ChallengeProof, request: Request, response: Response, db: Database):
    return await mfa.verify_login_mfa(db, data.challenge_token, data, request, response)


@auth.post("/mfa/recover", response_model=Tokens, response_model_exclude_none=True)
async def recover_mfa(data: RecoveryProof, request: Request, response: Response, db: Database):
    return await mfa.verify_login_mfa(
        db, data.challenge_token, Factor(recovery_code=data.recovery_code), request, response,
    )


@auth.post("/mfa/resend", status_code=202)
@auth.post("/2fa/resend", status_code=202, include_in_schema=False)
async def resend_mfa(data: ChallengeToken, request: Request, db: Database):
    user, challenge = await mfa.login_context(db, data.challenge_token)
    await mfa.resend_factor(db, user, challenge, request_ip(request))
    return {"next_action": "verify_login_otp"}


@auth.post("/mfa/setup", response_model=MfaSetupProgress, response_model_exclude_none=True)
async def setup_mfa(data: Setup, request: Request, db: Database, identity: CurrentUser):
    return await mfa.start_setup(db, identity, data, request_ip(request))


@auth.post("/mfa/setup/authorize", response_model=MfaSetupProgress | MfaSetupComplete, response_model_exclude_none=True)
async def authorize_mfa(data: SetupAuthorization, request: Request, response: Response, db: Database,
                        identity: CurrentUser):
    result = await mfa.authorize_setup(db, identity, data.setup_token, data, request_ip(request))
    if result["next_action"] == "login":
        delete_cookies(response)
    return result


@auth.post("/mfa/setup/confirm", response_model=MfaSetupComplete, response_model_exclude_none=True)
async def confirm_mfa(data: SetupProof, response: Response, db: Database, identity: CurrentUser):
    result = await mfa.confirm_setup(db, identity, data.setup_token, data.code)
    delete_cookies(response)
    return result


@auth.post("/mfa/setup/resend", status_code=202)
async def resend_setup(data: SetupToken, request: Request, db: Database, identity: CurrentUser):
    user, challenge = await mfa.setup_context(db, identity, data.setup_token, "mfa_current", "mfa_new")
    await mfa.resend_factor(db, user, challenge, request_ip(request))
    return {"next_action": "verify_current_mfa" if challenge.purpose == "mfa_current" else "verify_new_mfa"}


@auth.post("/mfa/setup/cancel", status_code=204)
async def cancel_setup(data: SetupToken, db: Database, identity: CurrentUser):
    _, challenge = await mfa.setup_context(db, identity, data.setup_token, "mfa_current", "mfa_new")
    otp.consume(challenge)
