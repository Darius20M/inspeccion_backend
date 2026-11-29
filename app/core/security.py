from datetime import UTC, datetime, timedelta
from hashlib import sha256
import hmac
from secrets import token_urlsafe
from uuid import UUID, uuid4

import jwt
from cryptography.fernet import Fernet
from fastapi import HTTPException
from pwdlib import PasswordHash
from starlette.concurrency import run_in_threadpool

from app.core.config import get_settings

password_hash = PasswordHash.recommended()
dummy_password_hash = password_hash.hash(token_urlsafe(32))


def now() -> datetime:
    return datetime.now(UTC)


def secret(name: str) -> str:
    value = getattr(get_settings(), name)
    if value is None:
        raise HTTPException(503, detail={"code": "AUTH_NOT_CONFIGURED"})
    return value.get_secret_value()


def cipher(name: str) -> Fernet:
    try:
        return Fernet(secret(name).encode())
    except ValueError:
        raise HTTPException(503, detail={"code": "AUTH_NOT_CONFIGURED"}) from None


def digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def fingerprint(value: str) -> str:
    return hmac.new(secret("otp_secret").encode(), value.encode(), "sha256").hexdigest()


async def hash_password(value: str) -> str:
    return await run_in_threadpool(password_hash.hash, value)


async def check_password(value: str, encoded: str | None) -> bool:
    matched = await run_in_threadpool(password_hash.verify, value, encoded or dummy_password_hash)
    return encoded is not None and matched


def issue_access_token(user_id: UUID, session_id: UUID, session_end: datetime) -> tuple[str, int]:
    settings = get_settings()
    issued = now()
    expires = min(issued + timedelta(minutes=settings.access_token_minutes), session_end)
    token = jwt.encode(
        {"sub": str(user_id), "sid": str(session_id), "jti": str(uuid4()), "kind": "access",
         "iat": issued, "nbf": issued, "exp": expires,
         "iss": f"inspeccion:{settings.app_env}", "aud": "inspeccion-api"},
        secret("jwt_secret"), algorithm="HS256",
    )
    return token, int((expires - issued).total_seconds())


def read_access_token(token: str) -> tuple[UUID, UUID]:
    try:
        claims = jwt.decode(
            token, secret("jwt_secret"), algorithms=["HS256"],
            issuer=f"inspeccion:{get_settings().app_env}", audience="inspeccion-api",
            options={"require": ["exp", "iat", "nbf", "sub", "sid", "jti", "kind"]},
        )
        if claims["kind"] != "access":
            raise ValueError
        UUID(claims["jti"])
        return UUID(claims["sub"]), UUID(claims["sid"])
    except (jwt.InvalidTokenError, ValueError, TypeError, AttributeError):
        raise HTTPException(401, detail={"code": "INVALID_ACCESS_TOKEN"},
                            headers={"WWW-Authenticate": "Bearer"}) from None
