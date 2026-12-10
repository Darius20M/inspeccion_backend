import base64
import hashlib
import json
from datetime import timedelta
from hmac import compare_digest
from secrets import token_urlsafe
from typing import Literal
from urllib.parse import urlencode, urlsplit

import httpx
import jwt
from fastapi import HTTPException, Request, Response
from pydantic import EmailStr, TypeAdapter, ValidationError
from sqlalchemy import delete, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import digest, hash_password, now
from app.modules.auth.models.social import SocialAttempt, SocialIdentity
from app.modules.auth.repositories.authentication import audit, is_platform_admin
from app.modules.auth.services.authentication import authenticate, create_session, login_challenge, request_ip
from app.modules.auth.services.legal import record_consent, registration_consent
from app.modules.users.models.user import User, UserRole

Provider = Literal["google", "apple"]
ENDPOINTS = {
    "google": ("https://accounts.google.com/o/oauth2/v2/auth", "https://oauth2.googleapis.com/token",
               "https://www.googleapis.com/oauth2/v3/certs", ("https://accounts.google.com", "accounts.google.com")),
    "apple": ("https://appleid.apple.com/auth/authorize", "https://appleid.apple.com/auth/token",
              "https://appleid.apple.com/auth/keys", ("https://appleid.apple.com",)),
}
MOBILE_RETURN = "chequeao://social-callback"
email_adapter = TypeAdapter(EmailStr)


def configured_return(target: str) -> str | None:
    if target == "mobile":
        return MOBILE_RETURN
    value = get_settings().social_web_return_url
    if not value:
        return None
    parsed = urlsplit(str(value))
    return str(value) if parsed.scheme == "https" and not (parsed.query or parsed.fragment or parsed.username or parsed.password) else None


def provider_config(provider: Provider, target: str) -> tuple[str, str] | None:
    settings = get_settings()
    host = settings.social_callback_origin
    origin = urlsplit(str(host or ""))
    if origin.scheme != "https" or origin.path not in {"", "/"} or origin.query or origin.fragment or origin.username:
        return None
    if provider == "google":
        client_id = settings.google_client_id if settings.google_client_secret else None
    else:
        client_id = settings.apple_client_id if all((settings.apple_team_id, settings.apple_key_id, settings.apple_private_key)) else None
    if not client_id or not configured_return(target):
        return None
    return client_id, str(host).rstrip("/") + f"/api/v1/auth/social/{provider}/callback"


def social_error(code: str = "SOCIAL_SIGN_IN_FAILED", status: int = 400) -> HTTPException:
    return HTTPException(status, detail={"code": code})


async def start_social(db: AsyncSession, provider: Provider, target: str, proof_hash: str) -> str:
    config = provider_config(provider, target)
    if not config:
        raise social_error("SOCIAL_UNAVAILABLE", 503)
    client_id, redirect_uri = config
    timestamp = now()
    await db.execute(delete(SocialAttempt).where(SocialAttempt.expires_at < timestamp))
    state, nonce, verifier = token_urlsafe(32), token_urlsafe(32), token_urlsafe(48)
    db.add(SocialAttempt(state_hash=digest(state), proof_hash=proof_hash, provider=provider, target=target,
                         nonce=nonce, verifier=verifier, expires_at=timestamp + timedelta(minutes=5)))
    params = {"client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code", "state": state, "nonce": nonce}
    if provider == "google":
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        params.update(scope="openid email profile", code_challenge=challenge, code_challenge_method="S256")
    else:
        params.update(scope="name email", response_mode="form_post")
    return ENDPOINTS[provider][0] + "?" + urlencode(params)


def client_secret(provider: Provider, client_id: str) -> str:
    settings = get_settings()
    if provider == "google":
        return settings.google_client_secret.get_secret_value()
    timestamp = now()
    return jwt.encode({
        "iss": settings.apple_team_id, "sub": client_id, "aud": "https://appleid.apple.com",
        "iat": timestamp, "exp": timestamp + timedelta(minutes=10),
    }, settings.apple_private_key.get_secret_value().replace("\\n", "\n"),
        algorithm="ES256", headers={"kid": settings.apple_key_id})


async def exchange_identity(provider: Provider, attempt: SocialAttempt, code: str, apple_user: str | None) -> tuple:
    config = provider_config(provider, attempt.target)
    if config is None:
        raise ValueError("Provider unavailable")
    client_id, redirect_uri = config
    _, token_url, keys_url, issuers = ENDPOINTS[provider]
    form = {"code": code, "client_id": client_id, "client_secret": client_secret(provider, client_id),
            "redirect_uri": redirect_uri, "grant_type": "authorization_code"}
    if provider == "google":
        form["code_verifier"] = attempt.verifier
    async with httpx.AsyncClient(timeout=7) as client:
        token = (await client.post(token_url, data=form)).raise_for_status().json()["id_token"]
        header = jwt.get_unverified_header(token)
        keys = (await client.get(keys_url)).raise_for_status().json()["keys"]
    if header.get("alg") != "RS256":
        raise ValueError("Invalid algorithm")
    key = next((key for key in keys if key.get("kid") == header.get("kid") and key.get("kty") == "RSA"), None)
    if not key:
        raise ValueError("Invalid signing key")
    claims = jwt.decode(token, jwt.PyJWK.from_dict(key), algorithms=["RS256"], audience=client_id,
                        issuer=issuers, options={"require": ["exp", "iat", "sub", "nonce"]})
    if not compare_digest(digest(claims["nonce"]), digest(attempt.nonce)) or claims.get("azp", client_id) != client_id:
        raise ValueError("Invalid nonce or authorized party")
    subject = claims["sub"]
    if not isinstance(subject, str) or not 1 <= len(subject) <= 255:
        raise ValueError("Invalid subject")
    email = None
    verified = claims.get("email_verified")
    if (verified is True or verified == "true") and claims.get("email"):
        email = str(email_adapter.validate_python(claims["email"])).casefold()
    name = claims.get("name")
    if provider == "apple" and apple_user:
        raw = json.loads(apple_user)
        person = raw.get("name", {}) if isinstance(raw, dict) else {}
        if isinstance(person, dict):
            name = " ".join(str(person.get(part) or "") for part in ("firstName", "lastName")).strip()
    # The Apple name is display metadata only, never used for account matching.
    clean_name = (" ".join(name.split())[:120] if isinstance(name, str) else "") or None
    return subject, email, clean_name


async def receive_callback(
    db: AsyncSession, provider: Provider, state: str, code: str | None, apple_user: str | None,
) -> str:
    attempt = await db.get(SocialAttempt, digest(state), with_for_update=True)
    if not attempt or attempt.provider != provider or attempt.expires_at <= now() or attempt.callback_at:
        raise social_error()
    destination = configured_return(attempt.target)
    if not destination:
        raise social_error()
    attempt.callback_at = now()
    await db.commit()
    try:
        if not code:
            raise ValueError("Cancelled")
        attempt.subject, attempt.email, attempt.full_name = await exchange_identity(provider, attempt, code, apple_user)
    except (httpx.HTTPError, ValueError, TypeError, KeyError, jwt.PyJWTError, ValidationError):
        attempt.failed = True
    return destination + "?" + urlencode({"social_state": state, "social_provider": provider})


async def attach_identity(db: AsyncSession, user: User, attempt: SocialAttempt) -> None:
    existing = await db.get(SocialIdentity, (attempt.provider, attempt.subject))
    if existing and existing.user_id == user.id:
        return
    provider_link = await db.scalar(select(SocialIdentity).where(
        SocialIdentity.user_id == user.id, SocialIdentity.provider == attempt.provider,
    ))
    if existing or provider_link:
        raise social_error("SOCIAL_ALREADY_LINKED", 409)
    result = await db.execute(insert(SocialIdentity).values(provider=attempt.provider, subject=attempt.subject,
        user_id=user.id).on_conflict_do_nothing().returning(SocialIdentity.user_id))
    if result.scalar_one_or_none() != user.id:
        raise social_error("SOCIAL_ALREADY_LINKED", 409)
    audit(db, "social_identity_linked", user.id)


async def finish_social(db: AsyncSession, provider: Provider, data, request: Request, response: Response) -> dict:
    if request.headers.get("origin"):
        raise social_error("INVALID_CLIENT", 403)
    attempt = await db.get(SocialAttempt, digest(data.state), with_for_update=True)
    if (not attempt or attempt.provider != provider or attempt.expires_at <= now()
            or not compare_digest(attempt.proof_hash, digest(data.proof)) or attempt.failed
            or not attempt.subject or attempt.challenge_hash):
        raise social_error()
    await db.execute(text("select pg_advisory_xact_lock(hashtextextended(:key, 11224))"),
                     {"key": attempt.provider + ":" + attempt.subject})
    identity = await db.get(SocialIdentity, (provider, attempt.subject))
    user = None
    if identity:
        user = await db.get(User, identity.user_id, with_for_update=True)
    elif attempt.email:
        user = await db.scalar(select(User).where(User.email == attempt.email))
        if user:
            if not data.password:
                raise social_error("SOCIAL_LINK_PASSWORD_REQUIRED", 409)
            user = await authenticate(db, attempt.email, data.password)
        else:
            consent = await registration_consent(db, data.legal_version)
            name = attempt.full_name or attempt.email.split("@", 1)[0][:120]
            password = await hash_password(token_urlsafe(48))
            user_id = await db.scalar(insert(User).values(
                full_name=name, email=attempt.email, password_hash=password, email_verified_at=now(),
            ).on_conflict_do_nothing(index_elements=[User.email]).returning(User.id))
            if user_id is None:
                raise social_error("SOCIAL_LINK_PASSWORD_REQUIRED", 409)
            user = await db.get(User, user_id)
            db.add(UserRole(user_id=user_id, role="CUSTOMER", status="active"))
            record_consent(db, user_id, consent)
            audit(db, "social_account_registered", user_id)
    if not user or not user.active or not user.email_verified_at or await is_platform_admin(db, user.id):
        raise social_error()
    if user.mfa_method:
        challenge = await login_challenge(db, user, "mobile", request_ip(request))
        if not identity:
            attempt.link_user_id = user.id
            attempt.challenge_hash = digest(challenge["challenge_token"])
            attempt.expires_at = now() + timedelta(seconds=challenge["expires_in"])
        else:
            await db.delete(attempt)
        return challenge
    if not identity:
        await attach_identity(db, user, attempt)
    await db.delete(attempt)
    return await create_session(db, user, "mobile", request, response, mfa_verified=False)


async def complete_social_link(db: AsyncSession, user: User, challenge_hash: str) -> None:
    attempt = await db.scalar(select(SocialAttempt).where(SocialAttempt.challenge_hash == challenge_hash,
        SocialAttempt.link_user_id == user.id, SocialAttempt.expires_at > now()).with_for_update())
    if attempt:
        await attach_identity(db, user, attempt)
        await db.delete(attempt)
