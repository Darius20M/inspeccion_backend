from asyncio import to_thread
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.websockets import WebSocketDisconnect

from app.core.config import get_settings
from app.api import dependencies
from app.core.security import hash_password, now, read_access_token
from app.modules.auth.models.authentication import AuthSession
from app.modules.checkout.models.checkout import Checkout, CheckoutOffer
from app.modules.checkout.services import fulfillment
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.markets.models.market import Market
from app.modules.providers.models.provider import Provider
from app.modules.users.models.user import User, UserRole
from app.roles.evaluator import service
from app.roles.evaluator.models import SearchPresence
from app.roles.evaluator.schemas import DrivingRoute
from tests.integration import test_authentication as auth
from tests.integration import test_checkout as checkout

pytestmark = auth.pytestmark
runtime = auth.runtime
marketplace = checkout.marketplace
dispatch_market = checkout.dispatch_market
live_home_market = checkout.live_home_market
simulator = checkout.simulator
POINT = {"latitude": 18.478, "longitude": -69.933}


@pytest.fixture
def workspace(runtime, monkeypatch):
    client, run, _ = runtime
    monkeypatch.setenv("REALTIME_SNAPSHOT_SECONDS", "1")
    get_settings.cache_clear()
    ids = {role: uuid4() for role in ("evaluator", "other", "customer")}
    async def seed(db):
        password = await hash_password(auth.PASSWORD)
        market = Market(country_code="DO", code="realtime", name="Santo Domingo", currency="DOP",
                        timezone="America/Santo_Domingo", active=True, estimate_min_samples=2, policy_version=1)
        db.add(market)
        for role, user_id in ids.items():
            db.add(User(id=user_id, full_name=role, email=f"realtime-{role}@example.com", password_hash=password, active=True, email_verified_at=now()))
        await db.flush()
        for role, user_id in ids.items():
            db.add(UserRole(user_id=user_id, role="CUSTOMER" if role == "customer" else "EVALUATOR", status="active"))
            if role != "customer":
                db.add(EvaluatorProfile(user_id=user_id, status="approved"))
        await db.flush()
        db.add(Provider(evaluator_id=ids["evaluator"], market_id=market.id, display_name="Evaluador QA", active=True))
    run(seed)
    tokens = {role: auth.login(client, f"realtime-{role}@example.com")["access_token"] for role in ids}
    yield client, run, tokens, ids
    get_settings.cache_clear()


@pytest.fixture
def live_market(live_home_market, monkeypatch):
    monkeypatch.setenv("REALTIME_SNAPSHOT_SECONDS", "1")
    get_settings.cache_clear()

    async def route(origin, destination):
        return DrivingRoute(provider="mapbox", distance_meters=1200, duration_seconds=240,
                            coordinates=[(origin.longitude, origin.latitude), (destination.longitude, destination.latitude)])

    monkeypatch.setattr(service, "shortest_driving_route", route)
    yield live_home_market
    get_settings.cache_clear()


def request(client, token, path, data=None, method="POST"):
    response = auth.call(client, "/evaluator" + path, data, auth=token, method=method)
    assert response.status_code == 200, response.text
    return response.json()


def test_search_socket_receives_committed_requests_offscreen_and_single_use_tickets(live_market):
    client, _, actors, slot, reviewers = live_market
    reviewer, token = next(iter(reviewers.items()))
    state = request(client, token, "/search/start", POINT)
    assert state["active"] and state["requests"] == []
    ticket = request(client, token, "/realtime-ticket")["ticket"]
    with client.websocket_connect("/api/v1/evaluator/realtime") as socket:
        socket.send_json({"type": "authenticate", "ticket": ticket})
        assert socket.receive_json()["active"]
        address = "Calle de prueba 42, Santo Domingo"
        confirmed = checkout.open_home_checkout(client, slot, actors["customer"], meeting_address=f"  {address}  ")
        assert confirmed["meeting_address"] == address
        retried = checkout.confirm(client, confirmed["id"], actors["customer"], meeting_address="Otra dirección")
        assert retried.status_code == 200 and retried.json()["meeting_address"] == address
        expected = checkout.inbox(client, {reviewer: token})[reviewer]
        delivered = socket.receive_json()
        assert [item["id"] for item in delivered["requests"]] == [expected["id"]]
        [offer] = delivered["requests"]
        selection = offer["selection"]
        assert offer["approximate"] and offer["vehicle"] == "Toyota RAV4 2021"
        assert "meeting_address" not in offer
        address_path = f'/requests/{offer["id"]}/address'
        assert request(client, token, address_path, method="GET") == {"address": address}
        assert selection["timing"] == "now" and selection["modality"] == "home"
        assert datetime.fromisoformat(selection["starts_at"]) == datetime.fromisoformat(expected["starts_at"])
        assert selection["duration_minutes"] == expected["duration_minutes"]
        assert selection["timezone"] == checkout.local_noon_timezone()
        assert selection["service_name"] and selection["vehicle_class"] and selection["extras"] == []
        other_token = next(value for label, value in reviewers.items() if label != reviewer)
        other = request(client, other_token, "/search/start", POINT)
        assert other["requests"] == []
        assert auth.call(client, "/evaluator" + address_path, auth=other_token, method="GET").status_code == 404
        with client.websocket_connect("/api/v1/evaluator/realtime") as replay:
            replay.send_json({"type": "authenticate", "ticket": ticket})
            assert replay.receive_json()["code"] == "INVALID_SOCKET_TICKET"
        request(client, token, "/search/stop", {"search_id": state["search_id"]})
        assert socket.receive_json()["active"] is False


def test_request_address_resolves_the_customer_selected_point(live_market, monkeypatch):
    client, _, actors, slot, reviewers = live_market
    token = next(iter(reviewers.values()))
    state = request(client, token, "/search/start", POINT)
    checkout.open_home_checkout(client, slot, actors["customer"])
    [offer] = request(client, token, "/search", method="GET")["requests"]
    path = f'/requests/{offer["id"]}/address'

    async def lookup(point):
        assert point == (checkout.LOCATION["latitude"], checkout.LOCATION["longitude"])
        return "Calle de prueba 42, Santo Domingo"

    monkeypatch.setattr(service, "reverse_address", lookup)
    response = auth.call(client, "/evaluator" + path, auth=token, method="GET")
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"address": "Calle de prueba 42, Santo Domingo"}

    async def lookup_during_stop(_):
        await to_thread(request, client, token, "/search/stop", {"search_id": state["search_id"]})
        return "Calle de prueba 42, Santo Domingo"

    monkeypatch.setattr(service, "reverse_address", lookup_during_stop)
    assert auth.call(client, "/evaluator" + path, auth=token, method="GET").status_code == 404


def test_unexpected_route_error_leaves_request_unassigned_and_retriable(live_market, monkeypatch):
    client, _, actors, slot, reviewers = live_market
    token = next(iter(reviewers.values()))
    request(client, token, "/search/start", POINT)
    checkout.open_home_checkout(client, slot, actors["customer"])
    state = request(client, token, "/search", method="GET")
    [item] = state["requests"]
    async def unavailable(*_):
        raise HTTPException(503, detail={"code": "UNEXPECTED_ROUTING_ERROR"})
    monkeypatch.setattr(service, "shortest_driving_route", unavailable)
    response = auth.call(client, f'/evaluator/requests/{item["id"]}/accept', {"search_id": state["search_id"]}, auth=token)
    assert response.status_code == 503 and response.json()["code"] == "UNEXPECTED_ROUTING_ERROR"
    current = request(client, token, "/search", method="GET")
    assert current["active"] and current["assignment"] is None
    assert item["id"] in {r["id"] for r in current["requests"]}


def test_permissions_expiry_and_stale_stop_do_not_leak_or_override_new_search(workspace):
    client, run, tokens, ids = workspace
    assert auth.call(client, "/evaluator/search/start", POINT, auth=tokens["customer"]).status_code == 403
    blocked = auth.call(client, "/evaluator/search/start", POINT, auth=tokens["other"])
    assert blocked.status_code == 403 and blocked.json()["code"] == "EVALUATOR_PROVIDER_INACTIVE"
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


def test_disabling_provider_stops_the_search_and_requires_an_explicit_restart(workspace):
    client, _, tokens, _ = workspace
    token = tokens["evaluator"]
    search = request(client, token, "/search/start", POINT)
    provider = checkout.expect(auth.call(client, "/me/provider", auth=token, method="GET"))
    profile = {key: provider[key] for key in ("market_id", "display_name")}
    checkout.expect(auth.call(client, "/me/provider", {**profile, "active": False}, auth=token, method="PUT"))
    assert request(client, token, "/search", method="GET")["active"] is False
    for endpoint, body, method in (
        ("/search/start", POINT, "POST"),
        ("/search/location", {**POINT, "search_id": search["search_id"]}, "PUT"),
    ):
        blocked = auth.call(client, "/evaluator" + endpoint, body, auth=token, method=method)
        assert blocked.status_code == 403 and blocked.json()["code"] == "EVALUATOR_PROVIDER_INACTIVE"
    checkout.expect(auth.call(client, "/me/provider", {**profile, "active": True}, auth=token, method="PUT"))
    assert request(client, token, "/search", method="GET")["active"] is False
    assert request(client, token, "/search/start", POINT)["search_id"] != search["search_id"]


def test_immediate_dispatch_uses_connected_candidates_and_refills_the_second_they_leave(live_market, monkeypatch):
    client, run, actors, slot, reviewers = live_market
    customer = actors["customer"]
    checkout.publish(client, actors, slot, "home", round_seconds=120, round_size=1)
    confirmed = checkout.open_home_checkout(client, slot, customer)
    checkout_id = UUID(confirmed["id"])
    assert checkout.inbox(client, reviewers) == {}

    async def timing(db):
        row = await db.get(Checkout, checkout_id)
        return row.next_action_at, row.deadline

    async def names_by_rank(db):
        return list(await db.scalars(select(Provider.display_name).join(
            CheckoutOffer, CheckoutOffer.provider_id == Provider.id,
        ).where(CheckoutOffer.checkout_id == checkout_id).order_by(CheckoutOffer.rank)))

    rank = run(names_by_rank)
    first, last = rank[0], rank[-1]
    last_state = request(client, reviewers[last], "/search/start", POINT)
    next_round, deadline = run(timing)
    assert next_round <= now() + fulfillment.LIVE_DISPATCH_RECHECK
    monkeypatch.setattr(fulfillment, "now", lambda: next_round)
    assert run(fulfillment.run_round)
    assert list(checkout.inbox(client, reviewers)) == [last]
    current = request(client, reviewers[last], "/search", method="GET")
    [offer] = current["requests"]
    assert offer["vehicle"] == "Toyota RAV4 2021"

    request(client, reviewers[last], "/search/stop", {"search_id": last_state["search_id"]})
    request(client, reviewers[first], "/search/start", POINT)
    next_round, _ = run(timing)
    assert next_round < datetime.fromisoformat(offer["expires_at"])
    assert run(fulfillment.run_round)
    assert list(checkout.inbox(client, reviewers)) == [first]
    assert request(client, reviewers[last], "/search", method="GET")["requests"] == []

    monkeypatch.setattr(fulfillment, "now", lambda: deadline)
    assert run(fulfillment.run_round)
    ended = checkout.expect(auth.call(client, f"/checkouts/{checkout_id}", auth=customer, method="GET"))
    assert ended["status"] == "unfulfilled" and ended["payment"]["status"] == "released"


def test_two_simultaneous_acceptances_cannot_assign_two_requests(live_market):
    client, _, actors, slot, reviewers = live_market
    token = next(iter(reviewers.values()))
    request(client, token, "/search/start", POINT)
    checkout.open_home_checkout(client, slot, actors["customer"])
    checkout.open_home_checkout(client, slot, actors["outsider"])
    state = request(client, token, "/search", method="GET")
    assert len(state["requests"]) == 2

    def accept(item):
        return auth.call(client, f'/evaluator/requests/{item["id"]}/accept', {"search_id": state["search_id"]}, auth=token)

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(accept, state["requests"]))
    assert sorted(response.status_code for response in responses) == [200, 409], [response.json() for response in responses]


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


def test_simulator_route_is_unavailable(workspace):
    client, _, tokens, _ = workspace
    assert auth.call(client, "/evaluator/search/test-requests", auth=tokens["evaluator"]).status_code == 404


@pytest.mark.parametrize("change, status", [("revoke", 401), ("move", 409)])
def test_revalidates_permissions_and_origin_after_external_routing(live_market, monkeypatch, change, status):
    client, run, actors, slot, reviewers = live_market
    token = next(iter(reviewers.values()))
    user_id, session_id = read_access_token(token)
    request(client, token, "/search/start", POINT)
    checkout.open_home_checkout(client, slot, actors["customer"])
    state = request(client, token, "/search", method="GET")
    [item] = state["requests"]
    async def external_call(origin, destination):
        async with AsyncSession(dependencies.get_engine()) as db, db.begin():
            if change == "revoke":
                row = await db.get(AuthSession, session_id)
                row.revoked_at = now()
            else:
                row = await db.get(SearchPresence, user_id)
                row.latitude += .01
        return DrivingRoute(provider="mapbox", distance_meters=1200, duration_seconds=240,
                            coordinates=[(origin.longitude, origin.latitude), (destination.longitude, destination.latitude)])
    monkeypatch.setattr(service, "shortest_driving_route", external_call)
    response = auth.call(client, f'/evaluator/requests/{item["id"]}/accept', {"search_id": state["search_id"]}, auth=token)
    assert response.status_code == status, response.text
    async def inspect(db):
        assert (await db.get(CheckoutOffer, UUID(item["id"]))).status == "offered"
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


def test_connection_limit_counts_each_user_even_on_the_same_network(workspace, monkeypatch):
    client, _, tokens, _ = workspace
    monkeypatch.setenv("REALTIME_TICKET_USER_LIMIT", "2")
    monkeypatch.setenv("AUTH_WRITE_IP_LIMIT", "1")
    get_settings.cache_clear()
    path = "/evaluator/realtime-ticket"
    assert auth.call(client, path).status_code == 401
    for _ in range(2):
        request(client, tokens["evaluator"], "/realtime-ticket")
    blocked = auth.call(client, path, auth=tokens["evaluator"])
    assert blocked.status_code == 429 and 1 <= int(blocked.headers["retry-after"]) <= 60
    request(client, tokens["other"], "/realtime-ticket")
    assert auth.call(client, "/customer/realtime-ticket", auth=tokens["customer"]).status_code == 200
