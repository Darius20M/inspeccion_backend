from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import UUID, uuid4
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.websockets import WebSocketDisconnect

from app.core.config import get_settings
from app.api import dependencies
from app.core.security import hash_password, now
from app.modules.auth.models.authentication import AuthSession
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.users.models.user import User, UserRole
from app.roles.evaluator import service
from app.roles.evaluator.models import SearchPresence, TestSearchRequest as FixtureRequest
from app.roles.evaluator.schemas import DrivingRoute
from tests.integration import test_authentication as auth

pytestmark = auth.pytestmark
runtime = auth.runtime
POINT = {"latitude": 18.478, "longitude": -69.933}


@pytest.fixture
def workspace(runtime, monkeypatch):
    client, run, _ = runtime
    monkeypatch.setenv("REALTIME_TEST_REQUESTS_ENABLED", "true")
    monkeypatch.setenv("REALTIME_SNAPSHOT_SECONDS", "1")
    get_settings.cache_clear()
    ids = {role: uuid4() for role in ("evaluator", "other", "customer")}
    async def seed(db):
        password = await hash_password(auth.PASSWORD)
        for role, user_id in ids.items():
            db.add(User(id=user_id, full_name=role, email=f"realtime-{role}@example.com", password_hash=password, active=True, email_verified_at=now()))
        await db.flush()
        for role, user_id in ids.items():
            db.add(UserRole(user_id=user_id, role="CUSTOMER" if role == "customer" else "EVALUATOR", status="active"))
            if role != "customer":
                db.add(EvaluatorProfile(user_id=user_id, status="approved"))
    run(seed)
    tokens = {role: auth.login(client, f"realtime-{role}@example.com")["access_token"] for role in ids}
    async def route(origin, destination):
        return DrivingRoute(provider="mapbox", distance_meters=1200, duration_seconds=240,
                            coordinates=[(origin.longitude, origin.latitude), (destination.longitude, destination.latitude)])
    monkeypatch.setattr(service, "shortest_driving_route", route)
    yield client, run, tokens, ids
    get_settings.cache_clear()


def request(client, token, path, data=None, method="POST"):
    response = auth.call(client, "/evaluator" + path, data, auth=token, method=method)
    assert response.status_code == 200, response.text
    return response.json()


def test_search_socket_receives_committed_requests_offscreen_and_single_use_tickets(workspace):
    client, _, tokens, _ = workspace
    token = tokens["evaluator"]
    state = request(client, token, "/search/start", POINT)
    assert state["active"] and state["requests"] == []
    ticket = request(client, token, "/realtime-ticket")["ticket"]
    with client.websocket_connect("/api/v1/evaluator/realtime") as socket:
        socket.send_json({"type": "authenticate", "ticket": ticket})
        assert socket.receive_json()["active"]
        seeded = request(client, token, "/search/test-requests")
        delivered = socket.receive_json()
        assert len(delivered["requests"]) == 3
        assert {r["id"] for r in delivered["requests"]} == {r["id"] for r in seeded["requests"]}
        other = request(client, tokens["other"], "/search/start", POINT)
        assert other["requests"] == []
        with client.websocket_connect("/api/v1/evaluator/realtime") as replay:
            replay.send_json({"type": "authenticate", "ticket": ticket})
            assert replay.receive_json()["code"] == "INVALID_SOCKET_TICKET"
        request(client, token, "/search/stop", {"search_id": state["search_id"]})
        assert socket.receive_json()["active"] is False


def test_acceptance_is_persisted_idempotent_and_returns_the_driving_route(workspace):
    client, run, tokens, _ = workspace
    token = tokens["evaluator"]
    state = request(client, token, "/search/start", POINT)
    [item, *_] = request(client, token, "/search/test-requests")["requests"]
    path = f'/requests/{item["id"]}/accept'
    accepted = request(client, token, path, {"search_id": state["search_id"]})
    repeated = request(client, token, path, {"search_id": state["search_id"]})
    assert accepted == repeated
    assert accepted["route"]["distance_meters"] == 1200
    assert accepted["booking_id"] is None and accepted["request"]["source"] == "test"
    status = request(client, token, "/search", method="GET")
    assert not status["active"] and status["assignment"] == accepted
    async def inspect(db):
        assert (await db.get(FixtureRequest, UUID(item["id"]))).accepted_at is not None
    run(inspect)


def test_route_failure_leaves_request_unassigned_and_retriable(workspace, monkeypatch):
    client, _, tokens, _ = workspace
    token = tokens["evaluator"]
    state = request(client, token, "/search/start", POINT)
    item = request(client, token, "/search/test-requests")["requests"][0]
    async def unavailable(*_):
        raise HTTPException(503, detail={"code": "MAPS_UNAVAILABLE"})
    monkeypatch.setattr(service, "shortest_driving_route", unavailable)
    response = auth.call(client, f'/evaluator/requests/{item["id"]}/accept', {"search_id": state["search_id"]}, auth=token)
    assert response.status_code == 503
    current = request(client, token, "/search", method="GET")
    assert current["active"] and current["assignment"] is None
    assert item["id"] in {r["id"] for r in current["requests"]}


def test_permissions_expiry_and_stale_stop_do_not_leak_or_override_new_search(workspace):
    client, run, tokens, ids = workspace
    assert auth.call(client, "/evaluator/search/start", POINT, auth=tokens["customer"]).status_code == 403
    token = tokens["evaluator"]
    first = request(client, token, "/search/start", POINT)
    request(client, token, "/search/stop", {"search_id": first["search_id"]})
    second = request(client, token, "/search/start", POINT)
    assert second["search_id"] != first["search_id"]
    assert request(client, token, "/search/stop", {"search_id": first["search_id"]})["active"]
    async def expire(db):
        row = await db.get(SearchPresence, ids["evaluator"])
        row.last_seen_at = now() - timedelta(minutes=5)
    run(expire)
    assert not request(client, token, "/search", method="GET")["active"]
    assert auth.call(client, "/customer/searches", {"checkout_id": str(uuid4()), "position": POINT, "vehicle_description": "Toyota"}, auth=tokens["customer"]).status_code == 501


def test_two_simultaneous_acceptances_cannot_assign_two_requests(workspace):
    client, _, tokens, _ = workspace
    token = tokens["evaluator"]
    state = request(client, token, "/search/start", POINT)
    requests = request(client, token, "/search/test-requests")["requests"]
    def accept(item):
        return auth.call(client, f'/evaluator/requests/{item["id"]}/accept', {"search_id": state["search_id"]}, auth=token).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(accept, requests[:2]))
    assert sorted(statuses) == [200, 409]


def test_socket_disconnects_after_revocation(workspace):
    client, run, tokens, ids = workspace
    token = tokens["evaluator"]
    request(client, token, "/search/start", POINT)
    ticket = request(client, token, "/realtime-ticket")["ticket"]
    with client.websocket_connect("/api/v1/evaluator/realtime") as socket:
        socket.send_json({"type": "authenticate", "ticket": ticket})
        assert socket.receive_json()["active"]
        async def revoke(db):
            for session in (await db.scalars(select(AuthSession).where(AuthSession.user_id == ids["evaluator"]))).all():
                session.revoked_at = now()
        run(revoke)
        assert socket.receive_json()["code"] == "INVALID_SESSION"
        with pytest.raises(WebSocketDisconnect):
            socket.receive_json()


def test_test_requests_are_disabled_in_production_even_if_flag_is_enabled(workspace, monkeypatch):
    client, _, tokens, _ = workspace
    monkeypatch.setattr(service, "get_settings", lambda: SimpleNamespace(app_env="prod", realtime_test_requests_enabled=True))
    assert auth.call(client, "/evaluator/search/test-requests", auth=tokens["evaluator"]).status_code == 404


@pytest.mark.parametrize("change, status", [("revoke", 401), ("move", 409)])
def test_revalidates_permissions_and_origin_after_external_routing(workspace, monkeypatch, change, status):
    client, run, tokens, ids = workspace
    token = tokens["evaluator"]
    state = request(client, token, "/search/start", POINT)
    item = request(client, token, "/search/test-requests")["requests"][0]
    async def external_call(origin, destination):
        async with AsyncSession(dependencies.get_engine()) as db, db.begin():
            if change == "revoke":
                row = await db.scalar(select(AuthSession).where(AuthSession.user_id == ids["evaluator"]))
                row.revoked_at = now()
            else:
                row = await db.get(SearchPresence, ids["evaluator"])
                row.latitude += .01
        return DrivingRoute(provider="mapbox", distance_meters=1200, duration_seconds=240,
                            coordinates=[(origin.longitude, origin.latitude), (destination.longitude, destination.latitude)])
    monkeypatch.setattr(service, "shortest_driving_route", external_call)
    response = auth.call(client, f'/evaluator/requests/{item["id"]}/accept', {"search_id": state["search_id"]}, auth=token)
    assert response.status_code == status, response.text
    async def inspect(db):
        assert (await db.get(FixtureRequest, UUID(item["id"]))).accepted_at is None
    run(inspect)


def test_rejects_cross_origin_socket_before_consuming_ticket(workspace):
    client, _, tokens, _ = workspace
    token = tokens["evaluator"]
    issued = request(client, token, "/realtime-ticket")["ticket"]
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/v1/evaluator/realtime", headers={"origin": "https://untrusted.example.com"}):
            pass
    with client.websocket_connect("/api/v1/evaluator/realtime", headers={"origin": "https://testserver"}) as socket:
        socket.send_json({"type": "authenticate", "ticket": issued})
        assert socket.receive_json()["type"] == "snapshot"
