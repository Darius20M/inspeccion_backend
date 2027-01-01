import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException, Request, Response
from pydantic import SecretStr

from app.modules.auth.routers import authentication
from app.modules.auth.schemas.authentication import Login
from app.modules.auth.services import authorization
from app.modules.auth.services.authentication import Principal

GATEWAY_KEY = "test-private-gateway-key-" * 3


def request(key=None):
    headers = [(b"x-revvy-admin-gateway", key.encode())] if key else []
    return Request({"type": "http", "method": "GET", "path": "/api/v1/admin/directory/users", "server": ("test", 80), "query_string": b"",
                    "headers": headers})


@pytest.fixture
def admin(monkeypatch):
    user = SimpleNamespace(id=uuid4(), mfa_method=None)
    settings = SimpleNamespace(private_admin_user_id=user.id, private_admin_gateway_key=SecretStr(GATEWAY_KEY))
    monkeypatch.setattr(authorization, "get_settings", lambda: settings)
    monkeypatch.setattr(authorization, "is_platform_admin", AsyncMock(return_value=True))
    monkeypatch.setattr(authentication, "is_platform_admin", AsyncMock(return_value=True))
    monkeypatch.setattr(authentication, "authenticate", AsyncMock(return_value=user))
    monkeypatch.setattr(authentication, "create_session", AsyncMock(return_value={"session": "test"}))
    return user, settings


@pytest.mark.parametrize("client,key,error", [
    ("web", None, "PRIVATE_ADMIN_GATEWAY_REQUIRED"),
    ("web", "wrong-key", "PRIVATE_ADMIN_GATEWAY_REQUIRED"),
    ("web", GATEWAY_KEY, None),
    ("mobile", None, None),
])
def test_private_admin_login(admin, client, key, error):
    payload = Login(email="evaluator@example.com", password="fixture password", client=client)
    login = authentication.login(payload, request(key), Response(), None)
    if error:
        with pytest.raises(HTTPException) as rejected:
            asyncio.run(login)
        assert rejected.value.detail == {"code": error}
        authentication.create_session.assert_not_awaited()
    else:
        assert asyncio.run(login) == {"session": "test"}
        assert authentication.create_session.await_args.args[2] == client
        assert authentication.create_session.await_args.kwargs["mfa_verified"] is False


@pytest.mark.parametrize("private,client,mfa,key,allowed", [
    (True, "web", False, GATEWAY_KEY, True),
    (True, "web", False, None, False),
    (True, "web", True, None, False),
    (True, "mobile", True, GATEWAY_KEY, False),
    (False, "web", False, GATEWAY_KEY, False),
    (False, "web", True, None, True),
])
def test_admin_operations_require_the_correct_session(admin, private, client, mfa, key, allowed):
    user, settings = admin
    if not private:
        settings.private_admin_user_id = uuid4()
    user.mfa_method = "totp" if mfa else None
    db = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(areas=None)))
    identity = Principal(user, SimpleNamespace(client=client, mfa_verified=mfa))
    access = authorization.require_platform_admin(db, identity, request(key))
    if allowed:
        assert asyncio.run(access) is identity
    else:
        with pytest.raises(HTTPException) as rejected:
            asyncio.run(access)
        assert rejected.value.status_code == 403


@pytest.mark.parametrize("role,code", [
    (SimpleNamespace(areas=None), None),
    (SimpleNamespace(areas=["people"]), None),
    (SimpleNamespace(areas=["payments"]), "ADMIN_AREA_REQUIRED"),
    (None, "ADMIN_AREA_REQUIRED"),
])
def test_limited_administrators_only_open_their_areas(admin, role, code):
    user, settings = admin
    settings.private_admin_user_id, user.mfa_method = uuid4(), "totp"
    db = SimpleNamespace(get=AsyncMock(return_value=role))
    identity = Principal(user, SimpleNamespace(client="web", mfa_verified=True))
    access = authorization.require_platform_admin(db, identity, request())
    if code is None:
        assert asyncio.run(access) is identity
    else:
        with pytest.raises(HTTPException) as rejected:
            asyncio.run(access)
        assert rejected.value.detail == {"code": code}
