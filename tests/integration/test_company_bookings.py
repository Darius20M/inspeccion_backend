from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import select

from app.core.security import now
from app.integrations.maps import client as maps
from app.modules.auth.models.authentication import AuthAuditEvent
from app.modules.bookings.services import booking as booking_service
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.memberships.models.membership import CompanyMembership
from app.modules.pricing.models.rate import Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.services import inspection_request as request_service
from tests.integration import test_catalog_pricing as catalog_test
from tests.integration.test_authentication import call, login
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
    assert call(client, path + "/assign", {"evaluator_id": str(ids["busy"])},
                auth=actor["owner"]).status_code == 409

    booking_url = f"/bookings/{booking['id']}"
    assert expect(call(client, booking_url, method="GET", auth=actor["team"])) == booking
    assert expect(call(client, "/me/assigned-bookings", method="GET", auth=actor["team"])) == [booking]
    assert expect(call(client, "/bookings", method="GET", auth=actor["customer"])) == [booking]
    assert expect(call(client, f"/bookings?before={booking['id']}", method="GET", auth=actor["customer"])) == []
    assert expect(call(client, f"/inspection-requests?before={pending['id']}", method="GET",
                       auth=actor["customer"])) == []
    assert call(client, booking_url, method="GET", auth=actor["outsider"]).status_code == 404
    assert call(client, booking_url + "/cancel", auth=actor["outsider"]).status_code == 404

    cancellation = expect(call(client, booking_url + "/cancel", {"reason": "Cambio de planes"}, auth=actor["customer"]))
    assert cancellation["status"] == "cancelled" and cancellation["cancellation"]["by"] == "customer"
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


def test_overlapping_center_assignments_and_cancellation_release_capacity(company_offer):
    client, run, ids, actor, company_id, local, home, _ = company_offer

    async def second_dispatcher(db):
        db.add(CompanyMembership(company_id=ids["company"], user_id=ids["other"], role="ADMIN", active=True))
    run(second_dispatcher)
    _, first = quote_and_submit(client, local, actor["customer"])
    _, second = quote_and_submit(client, local, actor["outsider"])
    _, at_home = quote_and_submit(client, home, actor["customer"])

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
    assert occupied.status_code == 409 and occupied.json()["code"] == "EVALUATOR_UNAVAILABLE"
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
