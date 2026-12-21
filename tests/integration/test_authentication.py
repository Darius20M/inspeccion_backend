import asyncio
import os
import re
from datetime import timedelta
from itertools import count
from uuid import uuid4

import pyotp
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.api import dependencies
from app.commands import bootstrap_admin
from app.core.config import get_settings
from app.core.security import now
from app.db.base import Base
from app.main import app
from app.modules.auth.models.authentication import AuthChallenge, EmailOutbox
from app.modules.auth.repositories import authentication as auth_repository
from app.modules.auth.services import mfa
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.users.models.user import User, UserRole
from app.workers import email_tasks

PASSWORD = "A long test password!"
APP_KEY = "test-app-key-" + "a" * 40
phone_sequence = count()
pytestmark = pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="Set TEST_DATABASE_URL for PostgreSQL tests")


@pytest.fixture
def runtime(monkeypatch):
    schema = f"test_auth_{uuid4().hex}"
    url = make_url(os.environ["TEST_DATABASE_URL"]).set(drivername="postgresql+psycopg")
    root_engine = create_engine(url, poolclass=NullPool, hide_parameters=True)
    args = {"options": f"-c search_path={schema},public"}
    metadata_engine = create_engine(url, connect_args=args, poolclass=NullPool, hide_parameters=True)
    with root_engine.begin() as connection:
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public"))
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    Base.metadata.create_all(metadata_engine, checkfirst=False)
    engine = create_async_engine(url, connect_args=args, poolclass=NullPool, hide_parameters=True)
    for key, value in {
        "APP_ENV": "dev", "APP_KEY": APP_KEY, "JWT_SECRET": "j" * 64, "OTP_SECRET": "o" * 64,
        "TOTP_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "MAIL_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "EVALUATOR_DOCUMENT_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "SMTP_HOST": "smtp.example.com", "SMTP_FROM": "robot@example.com",
        "SMTP_USER": "test-worker", "SMTP_PASSWORD": "test-worker-password",
        "AUTH_ALLOWED_ORIGINS": '["https://testserver"]',
        "PAYMENT_SIMULATION_ENABLED": "true", "PAYMENT_SIMULATION_IMMEDIATE_ENABLED": "true",
        "SCHEDULED_HOSTED_PAYMENT_ENABLED": "false",
    }.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    monkeypatch.setattr(dependencies, "get_engine", lambda: engine)
    monkeypatch.setattr(bootstrap_admin, "get_engine", lambda: engine)
    mail = []
    monkeypatch.setattr(email_tasks, "deliver", lambda *message: mail.append(message))

    def run(callback):
        async def call():
            async with AsyncSession(engine, expire_on_commit=False) as db, db.begin():
                return await callback(db)
        return asyncio.run(call())

    def messages():
        async def drain(db):
            while await email_tasks.send_one(db):
                await db.flush()
        run(drain)
        return mail

    with TestClient(app, base_url="https://testserver") as client:
        client.headers["app-key"] = APP_KEY
        client.headers["user-agent"] = "integration-suite"
        yield client, run, messages
    get_settings.cache_clear()
    with root_engine.begin() as connection:
        connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
    root_engine.dispose()
    metadata_engine.dispose()
    asyncio.run(engine.dispose())


def call(client, path, data=None, *, auth=None, method="POST", extra=None):
    headers = dict(extra or {})
    if auth:
        headers["Authorization"] = f"Bearer {auth}"
    return client.request(method, f"/api/v1{path}", json=data, headers=headers)


def register(client, email, account_type="customer", **extra):
    payload = {"email": email, "full_name": "Test User", "account_type": account_type,
               "password1": PASSWORD, "password2": PASSWORD, "phone": f"+1650555{next(phone_sequence):04d}", **extra}
    response = call(client, "/auth/register", payload)
    assert response.status_code == 202, response.text
    return response


def otp_for(messages, email, subject=None):
    body = [body for recipient, title, body in messages() if recipient == email and (subject is None or title == subject)][-1]
    return re.search(r"\b[0-9]{6}\b", body).group()


def verified(client, messages, email, **extra):
    register(client, email, **extra)
    code = otp_for(messages, email)
    assert call(client, "/auth/email-verification/confirm", {"email": email, "code": code, "password": PASSWORD}).status_code == 200
    return code


def login(client, email, *, client_type="mobile", password=PASSWORD):
    response = call(client, "/auth/login", {"email": email, "password": password, "client": client_type})
    assert response.status_code == 200, response.text
    return response.json()


def test_registration_otp_and_roles(runtime):
    client, run, messages = runtime
    evaluator = "professional@example.com"
    register(client, evaluator, "evaluator")
    failed = call(client, "/auth/login", {"email": evaluator, "password": PASSWORD})
    assert (failed.status_code, failed.json()["next_action"]) == (403, "verify_email")

    async def inspect(db):
        user = await db.scalar(select(User).where(User.email == evaluator))
        assert user.password_hash.startswith("$argon2id$")
        row = await db.scalar(select(EmailOutbox).where(EmailOutbox.recipient == evaluator))
        assert row.encrypted_body and "Tu código" not in row.encrypted_body
        challenge = await db.get(AuthChallenge, row.challenge_id)
        assert len(challenge.code_hash) == 64
    run(inspect)

    code = otp_for(messages, evaluator)
    assert any(to == evaluator and f"Tu código de CHEQUEAO es {code}." in body for to, _, body in messages())
    registration_payload = {"email": evaluator, "code": code}
    assert call(client, "/auth/password-reset/confirm", {
        **registration_payload, "password1": "other valid password", "password2": "other valid password",
    }).status_code == 401
    assert call(client, "/auth/email-verification/confirm", {**registration_payload, "password": PASSWORD}).status_code == 200
    assert call(client, "/auth/email-verification/confirm", {**registration_payload, "password": PASSWORD}).status_code == 401
    auth = login(client, evaluator)["access_token"]
    result = call(client, "/me", method="GET", auth=auth).json()
    assert result["roles"] == [{"role": "EVALUATOR", "status": "pending"}]
    assert result["evaluator_status"] == "pending"
    assert result["evaluator_verification_required"] is True

    owner = "owner@example.com"
    verified(client, messages, owner, account_type="company", company={
        "brand_name": "Taller", "legal_name": "Taller SRL", "country_code": "DO",
    })
    owner_profile = call(client, "/me", method="GET", auth=login(client, owner)["access_token"]).json()
    assert owner_profile["roles"] == []
    assert owner_profile["memberships"][0]["role"] == "OWNER"
    assert owner_profile["memberships"][0]["company_status"] == "pending"
    assert call(client, f"/admin/evaluators/{result['id']}/status", {"status": "approved"}, auth=auth,
                method="PATCH").status_code == 403
    rejected = call(client, "/auth/register", {"email": "new@example.com", "password1": PASSWORD,
                    "password2": PASSWORD, "full_name": "New", "account_type": "platform_admin"})
    assert rejected.status_code == 422
    assert PASSWORD not in rejected.text


def test_refresh_rotation_and_reuse(runtime, monkeypatch):
    client, _, messages = runtime
    monkeypatch.setenv("REFRESH_SESSION_LIMIT", "1")
    get_settings.cache_clear()
    email = "mobile@example.com"
    verified(client, messages, email)
    tokens = login(client, email)
    other = login(client, email)
    refreshed = call(client, "/auth/refresh", {"refresh_token": tokens["refresh_token"]})
    assert refreshed.status_code == 200
    new = refreshed.json()["access_token"]
    assert call(client, "/me", method="GET", auth=tokens["access_token"]).status_code == 401
    assert call(client, "/me", method="GET", auth=new).status_code == 200
    limited = call(client, "/auth/refresh", {"refresh_token": refreshed.json()["refresh_token"]})
    assert limited.status_code == 429 and "retry-after" in limited.headers
    assert call(client, "/auth/refresh", {"refresh_token": tokens["refresh_token"]}).status_code == 401
    assert call(client, "/me", method="GET", auth=new).status_code == 401
    assert call(client, "/me", method="GET", auth=other["access_token"]).status_code == 200
    assert call(client, "/auth/logout", auth=other["access_token"]).status_code == 204
    assert call(client, "/me", method="GET", auth=other["access_token"]).status_code == 401


def test_web_csrf_and_password_reset(runtime):
    client, _, messages = runtime
    email = "web@example.com"
    verified(client, messages, email)
    signed_in = call(client, "/auth/login", {"email": email, "password": PASSWORD, "client": "web"})
    assert signed_in.status_code == 200
    cookies = signed_in.headers.get_list("set-cookie")
    refresh_cookie = next(cookie for cookie in cookies if cookie.startswith("inspeccion_refresh_"))
    assert all(flag in refresh_cookie.lower() for flag in ("httponly", "secure", "samesite=strict", "path=/api/v1/auth"))
    tokens = signed_in.json()
    assert "refresh_token" not in tokens
    assert call(client, "/auth/refresh").status_code == 403
    refreshed = call(client, "/auth/refresh", extra={"x-csrf-token": tokens["csrf_token"]})
    assert refreshed.status_code == 200, refreshed.text
    assert call(client, "/auth/password-reset/request", {"email": email}).status_code == 202
    reset = otp_for(messages, email, "Recupera tu contraseña")
    new_password = "A different password!"
    reset_input = {"email": email, "code": reset, "password1": new_password}
    missing = call(client, "/auth/password-reset/confirm", reset_input)
    assert missing.status_code == 422
    mismatch = call(client, "/auth/password-reset/confirm", {**reset_input, "password2": PASSWORD})
    assert mismatch.status_code == 422 and new_password not in mismatch.text
    assert call(client, "/auth/password-reset/confirm", {
        **reset_input, "password2": new_password,
    }).status_code == 200
    assert call(client, "/me", method="GET", auth=refreshed.json()["access_token"]).status_code == 401
    assert call(client, "/auth/login", {"email": email, "password": PASSWORD}).status_code == 401
    assert login(client, email, client_type="web", password=new_password)["access_token"]


def test_change_password_requires_confirmation(runtime):
    client, _, messages = runtime
    email = "change@example.com"
    verified(client, messages, email)
    token = login(client, email)["access_token"]
    other = login(client, email)["access_token"]
    new_password = "A different password!"
    data = {"current_password": PASSWORD, "password1": new_password}

    assert call(client, "/auth/change-password", data, auth=token).status_code == 422
    assert call(client, "/auth/change-password", {**data, "password2": PASSWORD}, auth=token).status_code == 422
    assert call(client, "/me", method="GET", auth=token).status_code == 200
    changed = call(client, "/auth/change-password", {**data, "password2": new_password}, auth=token)
    assert changed.status_code == 200
    for previous in (token, other):
        assert call(client, "/me", method="GET", auth=previous).status_code == 401
    assert login(client, email, password=new_password)["access_token"]


def test_totp_encryption_replay_recovery_and_switch(runtime, monkeypatch):
    client, run, messages = runtime
    email = "totp@example.com"
    verified(client, messages, email)
    token = login(client, email)["access_token"]
    setup = call(client, "/auth/mfa/setup", {"current_password": PASSWORD, "method": "totp"}, auth=token).json()
    generator = pyotp.parse_uri(setup["provisioning_uri"])
    assert generator.issuer == "CHEQUEAO"
    current = now()
    monkeypatch.setattr(mfa, "now", lambda: current)
    confirmation = call(client, "/auth/mfa/setup/confirm", {
        "setup_token": setup["setup_token"], "code": generator.at(current),
    }, auth=token)
    assert confirmation.status_code == 200, confirmation.text
    recovery = confirmation.json()["recovery_codes"]
    assert len(recovery) == 10

    async def inspect(db):
        user = await db.scalar(select(User).where(User.email == email))
        assert user.totp_secret != generator.secret
        assert user.totp_secret.startswith("gAAAA")
    run(inspect)

    assert call(client, "/me", method="GET", auth=token).status_code == 401
    challenge = login(client, email)["challenge_token"]
    assert call(client, "/auth/mfa/verify", {"challenge_token": challenge, "code": generator.at(current)}).status_code == 401
    advanced = current + timedelta(seconds=30)
    monkeypatch.setattr(mfa, "now", lambda: advanced)
    result = call(client, "/auth/mfa/verify", {"challenge_token": challenge, "code": generator.at(advanced)})
    assert result.status_code == 200
    assert call(client, "/auth/mfa/verify", {"challenge_token": challenge, "code": generator.at(advanced)}).status_code == 401
    second = login(client, email)["challenge_token"]
    assert call(client, "/auth/mfa/recover", {"challenge_token": second, "recovery_code": recovery[0]}).status_code == 200
    third = login(client, email)["challenge_token"]
    assert call(client, "/auth/mfa/recover", {"challenge_token": third, "recovery_code": recovery[0]}).status_code == 401

    token = result.json()["access_token"]
    switch = call(client, "/auth/mfa/setup", {"current_password": PASSWORD, "method": "email"}, auth=token).json()
    assert switch["next_action"] == "verify_current_mfa"
    destination = call(client, "/auth/mfa/setup/authorize", {
        "setup_token": switch["setup_token"], "recovery_code": recovery[1],
    }, auth=token)
    assert destination.status_code == 200, destination.text
    new = otp_for(messages, email, "Verifica tu nuevo método")
    assert call(client, "/auth/mfa/setup/confirm", {
        "setup_token": destination.json()["setup_token"], "code": new,
    }, auth=token).status_code == 200
    login_step = login(client, email)
    assert login_step["method"] == "email"
    assert call(client, "/auth/mfa/verify", {
        "challenge_token": login_step["challenge_token"],
        "code": otp_for(messages, email, "Confirma tu inicio de sesión"),
    }).status_code == 200


def test_otp_expiry_resend_and_failure_limit(runtime):
    client, run, messages = runtime
    email = "limits@example.com"
    register(client, email)
    otp_for(messages, email)
    original_messages = len(messages())
    assert call(client, "/auth/email-verification/resend", {"email": email}).status_code == 202
    assert len(messages()) == original_messages

    async def expire(db):
        await db.execute(update(AuthChallenge).values(
            expires_at=now() - timedelta(seconds=1), sent_at=now() - timedelta(minutes=2),
        ))
    run(expire)
    assert call(client, "/auth/email-verification/resend", {"email": email}).status_code == 202
    fresh = otp_for(messages, email)
    wrong = "123456" if fresh != "123456" else "123457"
    for _ in range(5):
        assert call(client, "/auth/email-verification/confirm", {"email": email, "code": wrong, "password": PASSWORD}).status_code == 401
    assert call(client, "/auth/email-verification/confirm", {"email": email, "code": fresh, "password": PASSWORD}).status_code == 429


def test_bootstrap_company_invitation_and_role_isolation(runtime, monkeypatch):
    client, _, messages = runtime
    admin_email = "platform@example.com"
    asyncio.run(bootstrap_admin.bootstrap(admin_email, "Platform", PASSWORD))
    assert call(client, "/auth/email-verification/confirm", {
        "email": admin_email, "code": otp_for(messages, admin_email), "password": PASSWORD,
    }).status_code == 200
    assert call(client, "/auth/password-reset/request", {"email": admin_email}).status_code == 202
    assert all(subject != "Recupera tu contraseña" for _, subject, _ in messages())
    administrator = login(client, admin_email, client_type="web")["access_token"]
    owner_email, outsider_email, staff_email = "firma@example.com", "otra@example.com", "staff@example.com"
    for email in (owner_email, outsider_email):
        verified(client, messages, email, account_type="company", company={
            "brand_name": email, "legal_name": "Compañía", "country_code": "DO",
        })
    verified(client, messages, staff_email)
    owner_token, outsider_token, staff_token = [login(client, email)["access_token"] for email in (
        owner_email, outsider_email, staff_email
    )]
    company_id = call(client, "/me", method="GET", auth=owner_token).json()["memberships"][0]["company_id"]
    path = f"/admin/companies/{company_id}/status"
    assert call(client, path, {"status": "approved"}, auth=administrator, method="PATCH").json()["code"] == "PLATFORM_TOTP_REQUIRED"
    weaker = call(client, "/auth/mfa/setup", {"current_password": PASSWORD, "method": "email"}, auth=administrator)
    assert weaker.status_code == 403
    setup = call(client, "/auth/mfa/setup", {"current_password": PASSWORD, "method": "totp"}, auth=administrator).json()
    generator = pyotp.parse_uri(setup["provisioning_uri"])
    current = now()
    monkeypatch.setattr(mfa, "now", lambda: current)
    confirmed = call(client, "/auth/mfa/setup/confirm", {
        "setup_token": setup["setup_token"], "code": generator.at(current),
    }, auth=administrator)
    assert confirmed.status_code == 200
    advanced = current + timedelta(seconds=30)
    monkeypatch.setattr(mfa, "now", lambda: advanced)
    step = login(client, admin_email, client_type="web")
    administrator = call(client, "/auth/mfa/verify", {
        "challenge_token": step["challenge_token"], "code": generator.at(advanced),
    }).json()["access_token"]
    disable = call(client, "/auth/mfa/setup", {"current_password": PASSWORD, "action": "disable"}, auth=administrator)
    assert disable.status_code == 403
    switch = call(client, "/auth/mfa/setup", {"current_password": PASSWORD, "method": "email"}, auth=administrator)
    assert switch.status_code == 403
    assert call(client, path, {"status": "approved"}, auth=administrator, method="PATCH").status_code == 200
    invite_path = f"/companies/{company_id}/invitations"
    body = {"email": staff_email, "role": "EVALUATOR"}
    assert call(client, invite_path, body, auth=outsider_token).status_code == 404
    assert call(client, invite_path, body, auth=owner_token).status_code == 202
    invitation = [body for to, subject, body in messages() if to == staff_email and subject == "Invitación a una empresa"][-1]
    token = invitation.rsplit(" ", 1)[1]
    accept = "/companies/invitations/accept"
    assert call(client, accept, {"invitation_token": token}, auth=outsider_token).status_code == 404
    assert call(client, accept, {"invitation_token": token}, auth=staff_token).status_code == 200
    assert call(client, accept, {"invitation_token": token}, auth=staff_token).status_code == 404
    profile = call(client, "/me", method="GET", auth=staff_token).json()
    assert profile["evaluator_status"] == "pending"
    assert profile["roles"] == [{"role": "CUSTOMER", "status": "active"}]
    assert call(client, f"/companies/{company_id}/members/{profile['id']}", {"active": False},
                auth=owner_token, method="PATCH").status_code == 200
    assert call(client, f"/companies/{company_id}", method="GET", auth=staff_token).status_code == 404


def test_admin_with_approved_evaluator_role_has_separate_mobile_and_web_access(runtime, monkeypatch):
    client, run, messages = runtime
    email = "evaluator-admin@example.com"
    asyncio.run(bootstrap_admin.bootstrap(email, "Evaluator Admin", PASSWORD))
    assert call(client, "/auth/email-verification/confirm", {
        "email": email, "code": otp_for(messages, email), "password": PASSWORD,
    }).status_code == 200
    mobile_credentials = {"email": email, "password": PASSWORD, "client": "mobile"}
    rejected = call(client, "/auth/login", mobile_credentials)
    assert (rejected.status_code, rejected.json()["code"]) == (403, "PLATFORM_WEB_REQUIRED")

    async def evaluator_review(db, profile_status, role_status):
        user_id = await db.scalar(select(User.id).where(User.email == email))
        evaluator = await db.get(EvaluatorProfile, user_id)
        if evaluator is None:
            db.add(EvaluatorProfile(user_id=user_id, status=profile_status))
            db.add(UserRole(user_id=user_id, role="EVALUATOR", status=role_status))
        else:
            evaluator.status = profile_status
            role = await db.get(UserRole, (user_id, "EVALUATOR"))
            role.status = role_status

    run(lambda db: evaluator_review(db, "pending", "active"))
    rejected = call(client, "/auth/login", mobile_credentials)
    assert (rejected.status_code, rejected.json()["code"]) == (403, "PLATFORM_WEB_REQUIRED")
    run(lambda db: evaluator_review(db, "approved", "pending"))
    rejected = call(client, "/auth/login", mobile_credentials)
    assert (rejected.status_code, rejected.json()["code"]) == (403, "PLATFORM_WEB_REQUIRED")
    run(lambda db: evaluator_review(db, "approved", "active"))

    web_token = login(client, email, client_type="web")["access_token"]
    admin_path = "/admin/directory/users"
    assert call(client, admin_path, method="GET", auth=web_token).status_code == 403
    setup = call(client, "/auth/mfa/setup", {"current_password": PASSWORD, "method": "totp"}, auth=web_token).json()
    generator = pyotp.parse_uri(setup["provisioning_uri"])
    current = now()
    monkeypatch.setattr(mfa, "now", lambda: current)
    assert call(client, "/auth/mfa/setup/confirm", {
        "setup_token": setup["setup_token"], "code": generator.at(current),
    }, auth=web_token).status_code == 200

    def login_with_totp(client_type, at):
        monkeypatch.setattr(mfa, "now", lambda: at)
        challenge = login(client, email, client_type=client_type)
        assert challenge["method"] == "totp" and "access_token" not in challenge
        result = call(client, "/auth/mfa/verify", {
            "challenge_token": challenge["challenge_token"], "code": generator.at(at),
        })
        assert result.status_code == 200, result.text
        return result.json()

    mobile = login_with_totp("mobile", current + timedelta(seconds=30))
    refreshed = call(client, "/auth/refresh", {"refresh_token": mobile["refresh_token"]})
    assert refreshed.status_code == 200
    mobile_token = refreshed.json()["access_token"]
    profile = call(client, "/me", method="GET", auth=mobile_token).json()
    assert profile["roles"] == [{"role": "EVALUATOR", "status": "active"}]
    assert profile["evaluator_status"] == "approved"
    assert call(client, "/me/availability", method="GET", auth=mobile_token).status_code == 200
    assert call(client, admin_path, method="GET", auth=mobile_token).status_code == 403

    web = login_with_totp("web", current + timedelta(seconds=60))
    profile = call(client, "/me", method="GET", auth=web["access_token"]).json()
    assert {"role": "PLATFORM_ADMIN", "status": "active"} in profile["roles"]
    assert call(client, admin_path, method="GET", auth=web["access_token"]).status_code == 200
    assert call(client, "/me/availability", method="GET", auth=mobile_token).status_code == 200


def test_verification_password_and_concurrent_consumption(runtime):
    from concurrent.futures import ThreadPoolExecutor

    client, _, messages = runtime
    email = "concurrent@example.com"
    register(client, email)
    payload = {"email": email, "code": otp_for(messages, email), "password": PASSWORD}
    bad = call(client, "/auth/email-verification/confirm", {**payload, "password": "incorrect password"})
    assert bad.status_code == 401
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(call, client, "/auth/email-verification/confirm", payload) for _ in range(2)]
        assert sorted(future.result().status_code for future in futures) == [200, 401]


def test_smtp_retries_without_exposing_code(runtime, monkeypatch):
    client, run, messages = runtime
    email = "retry@example.com"
    register(client, email)
    worker = email_tasks.deliver

    def fail(*_):
        raise OSError("Relay unreachable")

    monkeypatch.setattr(email_tasks, "deliver", fail)
    assert messages() == []

    async def retry(db):
        row = await db.scalar(select(EmailOutbox).where(EmailOutbox.recipient == email))
        assert row.attempts == 1 and row.delivered_at is None and row.encrypted_body
        row.next_attempt_at = now()
    run(retry)

    monkeypatch.setattr(email_tasks, "deliver", worker)
    assert len(otp_for(messages, email)) == 6

    async def delivered(db):
        row = await db.scalar(select(EmailOutbox).where(EmailOutbox.recipient == email))
        assert row.encrypted_body is None and row.delivered_at is not None
    run(delivered)


def test_login_uses_progressive_cooldowns(runtime, monkeypatch):
    client, _, messages = runtime
    email = "backoff@example.com"
    verified(client, messages, email)
    monkeypatch.setenv("LOGIN_EMAIL_LIMIT", "2")
    get_settings.cache_clear()
    current = now()
    monkeypatch.setattr(auth_repository, "now", lambda: current)

    incorrect = {"email": email, "password": "incorrect password"}
    correct = {"email": email, "password": PASSWORD}
    for _ in range(2):
        assert call(client, "/auth/login", incorrect).status_code == 401
    blocked = call(client, "/auth/login", correct)
    assert blocked.status_code == 429 and blocked.headers["retry-after"] == "2"
    current += timedelta(seconds=3)
    assert call(client, "/auth/login", incorrect).status_code == 401
    blocked = call(client, "/auth/login", correct)
    assert blocked.status_code == 429 and blocked.headers["retry-after"] == "4"
    current += timedelta(seconds=5)
    assert call(client, "/auth/login", correct).status_code == 200


def test_attempt_limits_include_unknown_tokens_and_otp_requests(runtime, monkeypatch):
    client, _, _ = runtime
    monkeypatch.setenv("REFRESH_IP_LIMIT", "2")
    monkeypatch.setenv("OTP_IP_LIMIT", "2")
    get_settings.cache_clear()

    unknown = "x" * 43
    refresh_payload = {"refresh_token": unknown}
    for _ in range(2):
        assert call(client, "/auth/refresh", refresh_payload).status_code == 401
    assert call(client, "/auth/refresh", refresh_payload).status_code == 429

    challenge = {"challenge_token": unknown, "code": "000001"}
    assert call(client, "/auth/mfa/verify", challenge).status_code == 401
    assert call(client, "/auth/2fa/verify", challenge).status_code == 401
    assert call(client, "/auth/mfa/verify", challenge).status_code == 429

    mailbox = {"email": "unknown@example.com"}
    assert call(client, "/auth/password-reset/request", mailbox).status_code == 202
    assert call(client, "/auth/email-verification/resend", mailbox).status_code == 202
    assert call(client, "/auth/password-reset/resend", mailbox).status_code == 429


def test_customer_can_delete_account_and_reuse_email(runtime):
    client, run, messages = runtime
    email = "leaving@example.com"
    verified(client, messages, email)
    token = login(client, email)["access_token"]
    other = login(client, email)["access_token"]

    wrong = call(client, "/auth/delete-account", {"password": "not the password"}, auth=token)
    assert wrong.status_code == 401
    assert call(client, "/auth/delete-account", {"password": PASSWORD}, auth=token).status_code == 204
    for previous in (token, other):
        assert call(client, "/me", method="GET", auth=previous).status_code == 401
    assert call(client, "/auth/login", {"email": email, "password": PASSWORD, "client": "mobile"}).status_code == 401
    notice = [body for recipient, title, body in messages() if recipient == email and title == "Aviso de seguridad"]
    assert notice and "Eliminaste tu cuenta" in notice[-1]

    async def account(db):
        return (await db.execute(text(
            "SELECT email, full_name, phone, active FROM users WHERE full_name = 'Cuenta eliminada'"))).one()
    deleted = run(account)
    assert deleted.email.endswith("@deleted.chequeao.invalid") and deleted.phone is None and deleted.active is False
    verified(client, messages, email)
    assert login(client, email)["access_token"]


def test_evaluator_cannot_delete_account_from_app(runtime):
    client, _, messages = runtime
    email = "inspector-leaving@example.com"
    verified(client, messages, email, account_type="evaluator")
    token = login(client, email)["access_token"]
    refused = call(client, "/auth/delete-account", {"password": PASSWORD}, auth=token)
    assert refused.status_code == 409 and refused.json()["code"] == "ACCOUNT_DELETE_NOT_CUSTOMER"
