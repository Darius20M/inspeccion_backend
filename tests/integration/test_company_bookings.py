from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from time import monotonic, sleep
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text

from app.core.security import now
from app.integrations.maps import client as maps
from app.modules.auth.models.authentication import AuthAuditEvent
from app.modules.bookings.models.journey import BookingJourney
from app.modules.bookings.services import booking as booking_service
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.memberships.models.membership import CompanyInvitation, CompanyMembership
from app.modules.pricing.models.rate import Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.services import inspection_request as request_service
from app.modules.users.models.user import User
from tests.integration import test_catalog_pricing as catalog_test
from tests.integration.test_authentication import PASSWORD, call, login, otp_for, register, verified
from tests.integration.test_catalog_pricing import HOURS, center_fields, expect

pytestmark = catalog_test.pytestmark
runtime = catalog_test.runtime
marketplace = catalog_test.marketplace


@pytest.fixture
def company_offer(marketplace, monkeypatch):
    client, run, ids, actor, market, service, sedan, _, starts = marketplace
    company_id = str(ids["company"])
    profile = expect(call(client, f"/companies/{company_id}/provider", {
        "market_id": market, "display_name": "Taller",
    }, method="PUT", auth=actor["owner"]))
    prefix = f"/providers/{profile['id']}"
    center = expect(call(client, prefix + "/centers", center_fields(service), auth=actor["owner"]), 201)
    expect(call(client, prefix + "/coverage", {
        "latitude": 18.48, "longitude": -69.92, "max_drive_meters": 12_000,
    }, method="PUT", auth=actor["owner"]))
    rates = f"{prefix}/rates/{service}/{sedan}"
    for mode in ("center", "home"):
        expect(call(client, f"{rates}/{mode}", {"base_minor": 210_000}, method="PUT", auth=actor["owner"]))
    actor["busy"] = login(client, "busy@example.com")["access_token"]
    for employee in ("team", "busy"):
        expect(call(client, "/me/availability", {"company_id": company_id, "hours": HOURS},
                    method="PUT", auth=actor[employee]))

    async def distance(*_):
        return 3_500
    monkeypatch.setattr(maps, "driving_distance", distance)
    slot = {"provider_id": profile["id"], "service_type_id": service, "vehicle_class_id": sedan,
            "starts_at": starts.isoformat()}
    local = {**slot, "modality": "center", "center_id": center["id"]}
    home = {**slot, "modality": "home", "destination": {"latitude": 18.49, "longitude": -69.93}}
    return client, run, ids, actor, company_id, local, home, rates


def quote_and_submit(client, slot, bearer):
    quote = expect(call(client, "/quotes", slot, auth=bearer), 201)
    request = expect(call(client, "/inspection-requests", {"quote_id": quote["id"]}, auth=bearer), 201)
    return quote, request


def test_company_team_manages_invitations_and_assigns_new_evaluator(company_offer, runtime):
    client, run, _, actors, company_id, local, _, _ = company_offer
    _, _, messages = runtime
    invitations = f"/companies/{company_id}/invitations"
    members = f"/companies/{company_id}/members"
    accept = "/companies/invitations/accept"
    owner, admin = actors["owner"], actors["admin"]
    email = "new-evaluator@example.com"

    def invitation_token(recipient):
        bodies = [body for to, subject, body in messages()
                  if to == recipient and subject == "Invitación a una empresa"]
        return bodies[-1].rsplit(" ", 1)[1]

    def send(recipient, role="EVALUATOR"):
        return expect(call(client, invitations, {"email": recipient, "role": role}, auth=owner), 202)

    assert call(client, members, method="GET", auth=actors["outsider"]).status_code == 404
    assert call(client, invitations, method="GET", auth=actors["team"]).status_code == 403
    first = send(email)
    assert first["status"] == "pending"
    assert "token_hash" not in first and "invitation_token" not in first
    old_token = invitation_token(email)
    path = f"{invitations}/{first['id']}"
    assert call(client, path + "/resend", auth=actors["outsider"]).status_code == 404
    second = expect(call(client, path + "/resend", auth=owner), 202)
    assert second["id"] != first["id"]
    new_token = invitation_token(email)
    assert old_token != new_token
    assert call(client, path + "/resend", auth=owner).status_code == 409
    assert call(client, accept, {"invitation_token": new_token}, auth=actors["outsider"]).status_code == 404

    register(client, email)
    unverified = call(client, "/auth/login", {"email": email, "password": PASSWORD, "client": "mobile"})
    assert unverified.status_code == 403 and unverified.json()["code"] == "EMAIL_NOT_VERIFIED"
    expect(call(client, "/auth/email-verification/confirm", {
        "email": email, "password": PASSWORD, "code": otp_for(messages, email, "Verifica tu correo"),
    }))
    evaluator = login(client, email)["access_token"]
    assert call(client, accept, {"invitation_token": old_token}, auth=evaluator).status_code == 404
    membership = expect(call(client, accept, {"invitation_token": new_token}, auth=evaluator))
    assert membership == {"company_id": company_id, "role": "EVALUATOR", "active": True}
    assert call(client, accept, {"invitation_token": new_token}, auth=evaluator).status_code == 404
    evaluator_id = expect(call(client, "/me", method="GET", auth=evaluator))["id"]
    team = expect(call(client, members, method="GET", auth=owner))
    by_id = {member["user_id"]: member for member in team}
    assert by_id[evaluator_id]["evaluator_status"] == "pending"
    next_page = expect(call(client, f"{members}?after={team[0]['user_id']}&limit=1", method="GET", auth=owner))
    assert next_page == team[1:2]

    _, request = quote_and_submit(client, local, actors["customer"])
    request_path = f"/companies/{company_id}/inspection-requests/{request['id']}"
    eligible = request_path + "/eligible-evaluators"
    assert evaluator_id not in {row["id"] for row in expect(call(client, eligible, method="GET", auth=owner))}
    expect(call(client, f"/admin/evaluators/{evaluator_id}/status", {"status": "approved"},
                method="PATCH", auth=admin))
    expect(call(client, "/me/availability", {"company_id": company_id, "hours": HOURS}, method="PUT", auth=evaluator))
    assert evaluator_id in {row["id"] for row in expect(call(client, eligible, method="GET", auth=owner))}
    booking = expect(call(client, request_path + "/assign", {"evaluator_id": evaluator_id}, auth=owner), 201)
    assert booking["status"] == "confirmed" and booking["evaluator"]["id"] == evaluator_id
    [assigned] = expect(call(client, "/me/assigned-bookings", method="GET", auth=evaluator))
    assert booking.items() <= assigned.items() and assigned["inspection_status"] is None
    assert assigned["evaluator_details"]["customer"]["full_name"] and assigned["evaluator_details"]["service_name"]

    listing = f"/companies/{company_id}/inspection-requests"
    [row] = [item for item in expect(call(client, listing, method="GET", auth=owner)) if item["id"] == request["id"]]
    assert row["customer_name"] and row["service_name"] and row["can_reassign"]
    others = expect(call(client, eligible, method="GET", auth=owner))
    assert others and evaluator_id not in {item["id"] for item in others}
    other = others[0]
    assert call(client, request_path + "/assign", {"evaluator_id": str(uuid4())}, auth=owner).status_code == 409
    moved = expect(call(client, request_path + "/assign", {"evaluator_id": other["id"]}, auth=owner))
    assert moved["id"] == booking["id"] and moved["evaluator"] == other
    assert expect(call(client, "/me/assigned-bookings", method="GET", auth=evaluator)) == []
    expect(call(client, request_path + "/assign", {"evaluator_id": evaluator_id}, auth=owner))
    assert len(expect(call(client, "/me/assigned-bookings", method="GET", auth=evaluator))) == 1
    team = expect(call(client, members, method="GET", auth=owner))
    assert {member["user_id"]: member["evaluator_status"] for member in team}[evaluator_id] == "approved"

    manager_invite = send("outsider@example.com", "ADMIN")
    manager = actors["outsider"]
    expect(call(client, accept, {"invitation_token": invitation_token(manager_invite["email"])}, auth=manager))
    protected = send("manager@example.com", "ADMIN")
    protected_path = f"{invitations}/{protected['id']}"
    assert call(client, protected_path + "/resend", auth=manager).status_code == 403
    assert call(client, protected_path + "/revoke", auth=manager).status_code == 403
    assert call(client, invitations, {"email": protected["email"], "role": "EVALUATOR"},
                auth=manager).status_code == 403

    revocable = send("team@example.com")
    revoked_token = invitation_token(revocable["email"])
    revoke = f"{invitations}/{revocable['id']}/revoke"
    revoked = expect(call(client, revoke, auth=manager))
    assert revoked["status"] == "revoked" and expect(call(client, revoke, auth=manager)) == revoked
    assert call(client, accept, {"invitation_token": revoked_token}, auth=actors["team"]).status_code == 404
    expired = send("expired@example.com")

    async def expire(db):
        row = await db.get(CompanyInvitation, UUID(expired["id"]))
        row.expires_at = now() - timedelta(seconds=1)
    run(expire)
    assert call(client, f"{invitations}/{expired['id']}/resend", auth=owner).status_code == 409
    rows = expect(call(client, invitations, method="GET", auth=manager))
    states = {row["id"]: row["status"] for row in rows}
    assert states == {
        first["id"]: "superseded", second["id"]: "accepted", manager_invite["id"]: "accepted",
        protected["id"]: "pending", revocable["id"]: "revoked", expired["id"]: "expired",
    }


def test_book_home_from_quote_preserving_price_and_permissions(company_offer):
    client, run, ids, actor, company_id, _, home, rates = company_offer
    quote = expect(call(client, "/quotes", home, auth=actor["customer"]), 201)
    body = {"quote_id": quote["id"]}
    assert call(client, "/inspection-requests", body, auth=actor["outsider"]).status_code == 404
    assert call(client, "/inspection-requests", {**body, "status": "confirmed"},
                auth=actor["customer"]).status_code == 422
    pending = expect(call(client, "/inspection-requests", body, auth=actor["customer"]), 201)
    assert pending["status"] == "awaiting_assignment" and pending["booking_id"] is None
    assert expect(call(client, "/inspection-requests", body, auth=actor["customer"])) == pending

    path = f"/companies/{company_id}/inspection-requests/{pending['id']}"
    assert call(client, path, method="GET", auth=actor["outsider"]).status_code == 404
    assert call(client, path + "/eligible-evaluators", method="GET", auth=actor["team"]).status_code == 403
    available = expect(call(client, path + "/eligible-evaluators", method="GET", auth=actor["owner"]))
    assert {row["id"] for row in available} == {str(ids["team"]), str(ids["busy"])}
    assert call(client, path + "/assign", {"evaluator_id": str(ids["independent"])},
                auth=actor["owner"]).status_code == 409

    expect(call(client, rates + "/home", {"base_minor": 310_000}, auth=actor["owner"], method="PUT"))
    selected = {"evaluator_id": str(ids["team"])}
    booking = expect(call(client, path + "/assign", selected, auth=actor["owner"]), 201)
    assert booking["status"] == "confirmed" and booking["quote"] == quote
    assert booking["destination"] == home["destination"]
    assert booking["evaluator"]["id"] == selected["evaluator_id"]
    assert expect(call(client, path + "/assign", selected, auth=actor["owner"])) == booking
    assert call(client, path + "/assign", {"evaluator_id": str(ids["independent"])},
                auth=actor["owner"]).status_code == 409
    assert call(client, path + "/assign", {"evaluator_id": str(ids["busy"])},
                auth=actor["team"]).status_code == 403

    booking_url = f"/bookings/{booking['id']}"
    assert expect(call(client, booking_url, method="GET", auth=actor["team"])) == booking
    [assigned] = expect(call(client, "/me/assigned-bookings", method="GET", auth=actor["team"]))
    assert booking.items() <= assigned.items()
    assert expect(call(client, "/bookings", method="GET", auth=actor["customer"])) == [booking]
    assert expect(call(client, f"/bookings?before={booking['id']}", method="GET", auth=actor["customer"])) == []
    assert expect(call(client, f"/inspection-requests?before={pending['id']}", method="GET",
                       auth=actor["customer"])) == []
    latest = "/inspection-requests?updated_at_desc=true&limit=1"
    [recent] = expect(call(client, latest, method="GET", auth=actor["customer"]))
    assert recent["id"] == pending["id"] and recent["updated_at"]
    assert expect(call(client, f"{latest}&before={recent['id']}", method="GET", auth=actor["customer"])) == []
    assert call(client, booking_url, method="GET", auth=actor["outsider"]).status_code == 404
    assert call(client, booking_url + "/cancel", auth=actor["outsider"]).status_code == 404

    cancellation = expect(call(client, booking_url + "/cancel", {"reason": "Cambio de planes"}, auth=actor["customer"]))
    assert cancellation["status"] == "cancelled" and cancellation["cancellation"]["by"] == "customer"
    assert call(client, booking_url + "/inspection-rating", {"stars": 5}, auth=actor["customer"], method="PUT").status_code == 409
    assert expect(call(client, booking_url + "/cancel", {"reason": "Otro motivo"},
                       auth=actor["customer"])) == cancellation
    assert call(client, booking_url, method="GET", auth=actor["team"]).status_code == 404
    assert expect(call(client, "/me/assigned-bookings", method="GET", auth=actor["team"])) == []

    async def inspect(db):
        row = await db.get(InspectionRequest, UUID(pending["id"]))
        assert row.cancelled_by == ids["customer"]
        block = await db.scalar(select(CalendarBlock).where(CalendarBlock.evaluator_id == ids["team"]))
        assert block.status == "cancelled"
        event = await db.scalar(select(AuthAuditEvent).where(
            AuthAuditEvent.target_id == row.id, AuthAuditEvent.action == "inspection_cancelled",
        ))
        assert event.actor_id == ids["customer"]
    run(inspect)


def test_company_summary_follows_requests_and_the_team(company_offer):
    client, run, ids, actor, company_id, _, home, _ = company_offer
    path = f"/companies/{company_id}/summary"
    assert call(client, path, method="GET", auth=actor["outsider"]).status_code == 404
    assert call(client, path, method="GET", auth=actor["team"]).status_code == 403
    empty = expect(call(client, path, method="GET", auth=actor["owner"]))
    assert empty["currency"] == "DOP" and empty["income_this_week_minor"] == empty["requests_today"] == 0
    assert empty["income_by_day_minor"] == [0] * 7 and empty["appointments_today"] == 0
    assert {person["id"]: person["status"] for person in empty["team"]} == {str(ids["team"]): "free", str(ids["busy"]): "free"}

    _, request = quote_and_submit(client, home, actor["customer"])
    waiting = expect(call(client, path, method="GET", auth=actor["owner"]))
    assert waiting["requests_today"] == waiting["awaiting_assignment"] == 1
    root = f"/companies/{company_id}/inspection-requests"
    booking = expect(call(client, f"{root}/{request['id']}/assign", {"evaluator_id": str(ids["team"])}, auth=actor["owner"]), 201)
    assigned = expect(call(client, path, method="GET", auth=actor["owner"]))
    assert assigned["awaiting_assignment"] == 0 and all(person["status"] == "free" for person in assigned["team"])

    async def depart(db):
        db.add(BookingJourney(booking_id=UUID(booking["id"]), departed_at=now(), latitude=18.47, longitude=-69.9, received_at=now()))
    run(depart)
    travelling = expect(call(client, path, method="GET", auth=actor["owner"]))["team"][0]
    assert travelling["id"] == str(ids["team"]) and travelling["status"] == "on_the_way"
    assert travelling["position"] == {"latitude": 18.47, "longitude": -69.9} and travelling["request_id"] == request["id"]
    [listed] = expect(call(client, root, method="GET", auth=actor["owner"]))
    assert listed["departed_at"] and listed["arrived_at"] is None and listed["inspection_started_at"] is None

    async def arrive(db):
        journey = await db.get(BookingJourney, UUID(booking["id"]))
        journey.arrived_at, journey.latitude, journey.longitude = now(), None, None
    run(arrive)
    arrived = expect(call(client, path, method="GET", auth=actor["owner"]))["team"][0]
    assert arrived["status"] == "arrived" and arrived["position"] == home["destination"]


def test_overlapping_center_assignments_and_cancellation_release_capacity(company_offer, runtime):
    client, run, ids, actor, company_id, local, home, _ = company_offer
    _, _, messages = runtime

    async def second_dispatcher(db):
        db.add(CompanyMembership(company_id=ids["company"], user_id=ids["other"], role="ADMIN", active=True))
    run(second_dispatcher)
    _, first = quote_and_submit(client, local, actor["customer"])
    _, second = quote_and_submit(client, local, actor["outsider"])
    email = "home-customer@example.com"
    verified(client, messages, email)
    _, at_home = quote_and_submit(client, home, login(client, email)["access_token"])

    root = f"/companies/{company_id}/inspection-requests"
    offers = [(first, "team", "owner"), (second, "busy", "other")]

    def assign(offer):
        request, evaluator, dispatcher = offer
        return call(client, f"{root}/{request['id']}/assign", {"evaluator_id": str(ids[evaluator])},
                    auth=actor[dispatcher])

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(assign, offers))
    assert sorted(response.status_code for response in results) == [201, 409]
    winner = next(index for index, response in enumerate(results) if response.status_code == 201)
    loser = 1 - winner
    assert results[loser].json()["code"] == "CENTER_AT_CAPACITY"
    first_request, first_evaluator, dispatcher = offers[winner]
    occupied = assign((at_home, first_evaluator, dispatcher))
    assert occupied.status_code == 409 and occupied.json()["code"] == "EVALUATOR_HAS_ACTIVE_BOOKING"
    cancelled = expect(call(client, f"{root}/{first_request['id']}/cancel", auth=actor[dispatcher]))
    assert cancelled["cancellation"]["by"] == "company"
    assert expect(assign(offers[loser]), 201)["status"] == "confirmed"
    assert expect(assign((at_home, first_evaluator, dispatcher)), 201)["status"] == "confirmed"


def test_expired_quote_and_cancelled_pending_request_cannot_be_assigned(company_offer, monkeypatch):
    client, run, ids, actor, company_id, local, _, _ = company_offer
    quote, pending = quote_and_submit(client, local, actor["customer"])
    other = expect(call(client, "/quotes", local, auth=actor["customer"]), 201)

    async def expiry(db):
        for quote_id in (quote["id"], other["id"]):
            row = await db.get(Quote, UUID(quote_id))
            row.expires_at = now() - timedelta(seconds=1)
    run(expiry)

    assert call(client, "/inspection-requests", {"quote_id": other["id"]},
                auth=actor["customer"]).json()["code"] == "QUOTE_EXPIRED"
    assert expect(call(client, "/inspection-requests", {"quote_id": quote["id"]},
                       auth=actor["customer"]))["id"] == pending["id"]
    url = f"/inspection-requests/{pending['id']}/cancel"
    cancelled = expect(call(client, url, auth=actor["customer"]))
    assert cancelled["booking_id"] is None and cancelled["status"] == "cancelled"
    endpoint = f"/companies/{company_id}/inspection-requests/{pending['id']}/assign"
    assert call(client, endpoint, {"evaluator_id": str(ids["team"])}, auth=actor["owner"]).status_code == 409

    _, waiting = quote_and_submit(client, local, actor["customer"])
    closed_at = datetime.fromisoformat(local["starts_at"]) + timedelta(seconds=1)
    monkeypatch.setattr(request_service, "now", lambda: closed_at)
    monkeypatch.setattr(booking_service, "now", lambda: closed_at)
    assert expect(call(client, f"/inspection-requests/{waiting['id']}", method="GET",
                       auth=actor["customer"]))["status"] == "expired"
    endpoint = f"/companies/{company_id}/inspection-requests/{waiting['id']}/assign"
    expired_assignment = call(client, endpoint, {"evaluator_id": str(ids["team"])}, auth=actor["owner"])
    assert expired_assignment.status_code == 409 and expired_assignment.json()["code"] == "REQUEST_EXPIRED"


def test_customer_cancellation_racing_assignment_never_leaves_an_active_block(company_offer):
    client, run, ids, actor, company_id, local, _, _ = company_offer
    _, pending = quote_and_submit(client, local, actor["customer"])
    assign_path = f"/companies/{company_id}/inspection-requests/{pending['id']}/assign"
    cancel_path = f"/inspection-requests/{pending['id']}/cancel"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assignment = pool.submit(call, client, assign_path, {"evaluator_id": str(ids["team"])},
                                 auth=actor["owner"])
        cancellation = pool.submit(call, client, cancel_path, auth=actor["customer"])
        assert assignment.result().status_code in {201, 409}
        assert expect(cancellation.result())["status"] == "cancelled"

    async def inspect(db):
        blocks = (await db.scalars(select(CalendarBlock).where(CalendarBlock.evaluator_id == ids["team"]))).all()
        assert all(block.status == "cancelled" for block in blocks)
    run(inspect)


def respond_while_customer_is_held(run, customer_id, row, respond):
    """Calls `respond` with the customer locked and checks that, while it waits, it has not taken `row`."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        async def hold_customer(db):
            await db.get_one(User, customer_id, with_for_update=True)
            pid = await db.scalar(text("SELECT pg_backend_pid()"))
            waiting = pool.submit(respond)
            deadline = monotonic() + 10
            while not await db.scalar(text(
                "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE NOT granted AND :pid = ANY(pg_blocking_pids(pid)))"), {"pid": pid}):
                assert not waiting.done() and monotonic() < deadline
                sleep(0.02)
            # Fails right away if the waiting call already took the row.
            assert await db.scalar(row.with_for_update(nowait=True)) is not None
            return waiting
        return run(hold_customer).result()


@pytest.mark.parametrize("path,role", [
    ("/companies/{company_id}/inspection-requests/{request_id}/assign", "owner"),
    ("/admin/control/bookings/{request_id}/assign", "admin"),
])
def test_assignment_waits_for_the_customer_without_holding_the_request(company_offer, path, role):
    """A cancellation already holds the customer when it asks for the request: the opposite order is a deadlock."""
    client, run, ids, actor, company_id, local, _, _ = company_offer
    _, pending = quote_and_submit(client, local, actor["customer"])
    target = path.format(company_id=company_id, request_id=pending["id"])

    response = respond_while_customer_is_held(
        run, ids["customer"], select(InspectionRequest.id).where(InspectionRequest.id == UUID(pending["id"])),
        lambda: call(client, target, {"evaluator_id": str(ids["team"])}, auth=actor[role]))
    assert response.status_code in {200, 201}
