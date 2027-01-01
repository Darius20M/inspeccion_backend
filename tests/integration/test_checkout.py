from base64 import b64decode, b64encode
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from io import BytesIO
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from PIL import Image
from pypdf import PdfReader
from sqlalchemy import select, update

from app.core.config import get_settings
from app.core.security import now
from app.modules.availability.models.availability import Availability
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.bookings.models.booking import Booking
from app.modules.catalog.models.service_type import VehicleClass
from app.modules.centers.models.center import Center
from app.modules.checkout.models.checkout import Checkout, CheckoutOffer, CheckoutQuote
from app.modules.checkout.services.fulfillment import prepare_round, purge_expired_quote_addresses, run_round
from app.modules.eligibility.models.coverage import HomeCoverage
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.inspections.services import inspection
from app.modules.ledger.models.entry import PaymentEntry
from app.modules.markets.models.market import Market
from app.modules.payments.models.payment import DLocalGoSandboxOrder, Payment, PayPalSandboxOrder
from app.modules.payments.services import payment
from app.modules.pricing.models.rate import ProviderRate, RateVersion
from app.modules.providers.models.provider import Provider
from app.modules.vehicles.models.vehicle import VehicleModel
from tests.integration import test_catalog_pricing as catalog_tests
from tests.integration import test_company_bookings as company_tests
from tests.integration import test_independent_dispatch as dispatch_tests
from tests.integration.test_authentication import call, login
from tests.integration.test_catalog_pricing import expect

pytestmark = catalog_tests.pytestmark
runtime = catalog_tests.runtime
marketplace = catalog_tests.marketplace
dispatch_market = dispatch_tests.dispatch_market
company_offer = company_tests.company_offer
def local_noon_timezone():
    offset = now().hour - 12
    return f"Etc/GMT{offset:+d}" if offset else "UTC"


@pytest.fixture
def live_home_market(dispatch_market):
    client, run, actors, slot, _ = dispatch_market
    all_day = [{"weekday": day, "start_minute": 0, "end_minute": 1440} for day in range(7)]

    async def prepare(db):
        await db.execute(update(Availability).values(hours=all_day))
        await db.execute(update(Market).values(timezone=local_noon_timezone()))

    run(prepare)
    publish(client, actors, slot, "home", round_seconds=120, round_size=7)
    return dispatch_market


def open_home_checkout(client, slot, customer, payment="sim_approved", *, meeting_address=None, location=None):
    data = {**slot, "starts_at": None, "modality": "home", "channel": "automatic", "timing": "now",
            "location": location or LOCATION, "vehicle_description": "Toyota RAV4 2021"}
    quote = expect(call(client, "/checkout-quotes", data, auth=customer), 201)
    return expect(confirm(client, quote["id"], customer, payment, meeting_address=meeting_address), 201)


@pytest.mark.parametrize("waive", [False, True])
def test_customer_cancellation_uses_accepted_policy_and_verified_arrival(live_home_market, monkeypatch, waive):
    client, run, actors, slot, reviewers = live_home_market
    monkeypatch.setenv("CANCELLATION_FEES_TEST_ENABLED", "true")
    get_settings.cache_clear()
    publish(client, actors, slot, "home", cancellation={"cap_minor": 60_000})
    customer = actors["customer"]
    destination = {"latitude": 18.492645, "longitude": -69.931728}
    name, evaluator = next(iter(reviewers.items()))
    expect(call(client, "/evaluator/search/start", LOCATION, auth=evaluator))
    data = {**slot, "starts_at": None, "modality": "home", "channel": "automatic", "timing": "now", "location": destination}
    quote = expect(call(client, "/checkout-quotes", data, auth=customer), 201)
    quote_id = quote["id"]
    assert quote["cancellation_terms"]["grace_minutes"] == 5
    assert confirm(client, quote_id, customer).json()["code"] == "CANCELLATION_POLICY_ACCEPTANCE_REQUIRED"
    consent = f"/checkout-quotes/{quote_id}/cancellation-acceptance"
    body = {"policy_id": quote["cancellation_policy_id"]}
    assert call(client, consent, body, method="PUT", auth=actors["outsider"]).status_code == 404
    assert call(client, consent, body, method="PUT", auth=customer).status_code == 204
    expect(confirm(client, quote_id, customer), 201)
    search_state = expect(call(client, "/evaluator/search", method="GET", auth=evaluator))
    offer = inbox(client, reviewers)[name]
    accepted = expect(call(client, f"/evaluator/requests/{offer['id']}/accept",
                           {"search_id": search_state["search_id"]}, auth=evaluator))
    booking_id = UUID(accepted["booking_id"])
    path = f"/bookings/{booking_id}"
    cancel_path = path + "/cancel-live"
    preview_path = path + "/cancellation-preview"
    assert call(client, preview_path, method="GET", auth=evaluator).status_code == 404
    assert expect(call(client, preview_path, method="GET", auth=customer))["stage"] == "grace"
    assert call(client, cancel_path, {}, auth=evaluator).json()["code"] == "CANCELLATION_REASON_REQUIRED"

    async def end_grace(db):
        booking = await db.get_one(Booking, booking_id)
        booking.confirmed_at -= timedelta(minutes=6)
    run(end_grace)
    first = expect(call(client, preview_path, method="GET", auth=customer))
    assert first["stage"] == "assigned" and first["fee_minor"] > 0
    expect(call(client, path + "/journey/location", {**destination, "accuracy_meters": 8}, method="PUT", auth=evaluator))
    assert call(client, cancel_path, {"accepted_fee_minor": first["fee_minor"]}, auth=customer).json()["code"] == "CANCELLATION_AMOUNT_CHANGED"
    assert expect(call(client, path + "/journey", method="GET", auth=customer))["status"] == "arrived"
    arrival = expect(call(client, preview_path, method="GET", auth=customer))
    assert arrival["stage"] == "arrived" and arrival["fee_minor"] == 60_000
    if waive:
        endpoint = f"/admin/checkouts/{quote_id}/cancellation-waiver"
        assert call(client, endpoint, {"reason": "Incumplimiento validado"}, auth=customer).status_code == 403
        assert call(client, endpoint, {"reason": "Incumplimiento validado"}, auth=actors["admin"]).status_code == 204
        arrival = expect(call(client, preview_path, method="GET", auth=customer))
        assert arrival["stage"] == "waived" and arrival["fee_minor"] == 0
    for _ in range(2):
        assert expect(call(client, cancel_path, {"accepted_fee_minor": arrival["fee_minor"]}, auth=customer))["status"] == "cancelled"
    async def ledger(db):
        return {entry.kind: (entry.amount_minor, entry.provider_minor, entry.platform_minor) for entry in await db.scalars(
            select(PaymentEntry).where(PaymentEntry.checkout_id == UUID(quote_id)))}
    entries = run(ledger)
    assert entries["release"][0] == arrival["release_minor"]
    if waive:
        assert "cancellation_fee" not in entries
    else:
        assert entries["cancellation_fee"] == (60_000, 48_000, 12_000)


@pytest.mark.parametrize("routing_available", [True, False])
def test_evaluator_realtime_accepts_existing_checkout_offer_without_a_second_booking(live_home_market, monkeypatch,
                                                                                  routing_available):
    from app.roles.evaluator import service as realtime
    from app.roles.evaluator.models import SearchPresence
    from app.roles.evaluator.schemas import DrivingRoute
    client, run, actors, slot, reviewers = live_home_market
    exact = {"latitude": 18.492645, "longitude": -69.931728}
    fresh_origin = {"latitude": 18.476231, "longitude": -69.924817}

    async def route(origin, destination):
        assert origin.model_dump() == fresh_origin
        assert destination.model_dump() == exact
        if not routing_available:
            raise HTTPException(503, detail={"code": "MAPS_UNAVAILABLE"})
        return DrivingRoute(provider="mapbox", distance_meters=3500, duration_seconds=600,
                            coordinates=[(origin.longitude, origin.latitude), (destination.longitude, destination.latitude)])

    monkeypatch.setattr(realtime, "shortest_driving_route", route)
    customer = actors["customer"]
    methods = expect(call(client, "/me/payment-methods", auth=customer, method="GET"))
    assert [(method["id"], method["last4"], method["live"]) for method in methods] == [
        ("sim_approved", "4242", False), ("sim_mastercard", "4444", False),
    ]
    reviewer, token = next(iter(reviewers.items()))
    expect(call(client, "/evaluator/search/start", LOCATION, auth=token))
    other_session = login(client, f"{reviewer}@example.com")["access_token"]
    other_state = expect(call(client, "/evaluator/search", auth=other_session, method="GET"))
    assert not other_state["active"] and other_state["search_id"] is None and other_state["position"] is None
    address = "Av. Winston Churchill 115"
    checkout = open_home_checkout(client, slot, customer, "sim_mastercard", meeting_address=address, location=exact)
    assert checkout["payment"]["status"] == "authorized" and checkout["payment"]["mode"] == "simulated"
    offers = inbox(client, reviewers)
    state = expect(call(client, "/evaluator/search", method="GET", auth=token))
    item = next(row for row in state["requests"] if row["id"] == offers[reviewer]["id"])
    assert item["source"] == "checkout" and item["approximate"] and item["position"] != exact
    evaluator_offer = f'/evaluator/requests/{item["id"]}/accept'
    search_command = {"search_id": state["search_id"]}
    updated_position = expect(call(client, "/evaluator/search/location", {**search_command, **fresh_origin},
                                   method="PUT", auth=token))
    assert updated_position["position"] == fresh_origin
    active_path = "/customer/active-state"
    monkeypatch.setenv("REALTIME_SNAPSHOT_SECONDS", "25")
    get_settings.cache_clear()
    assignment_ticket = expect(call(client, "/customer/realtime-ticket", auth=customer))["ticket"]
    with ThreadPoolExecutor(max_workers=1) as pool, client.websocket_connect("/api/v1/customer/realtime") as socket:
        socket.send_json({"type": "authenticate", "ticket": assignment_ticket})
        assert pool.submit(socket.receive_json).result(timeout=7)["flow"]["status"] == "searching"
        accepted = expect(call(client, evaluator_offer, search_command, auth=token))
        assigned_event = pool.submit(socket.receive_json).result(timeout=7)
        assert assigned_event["flow"]["booking_id"] == accepted["booking_id"]
        assert assigned_event["flow"]["status"] == "assigned"
    assert accepted["booking_id"] and not accepted["request"]["approximate"]
    assert accepted["request"]["position"] == exact
    assert accepted["status"] == "assigned"
    assert expect(call(client, evaluator_offer, search_command, auth=token)) == accepted
    assert expect(call(client, "/evaluator/search", auth=token, method="GET"))["assignment"] == accepted
    assert expect(call(client, "/evaluator/search", auth=other_session, method="GET"))["assignment"] == accepted
    original = expect(call(client, f'/checkout-offers/{item["id"]}/accept', auth=token))
    assert original["booking_id"] == accepted["booking_id"]
    booking_path = f'/bookings/{accepted["booking_id"]}'
    checkout_path = f'/checkouts/{checkout["id"]}'
    consent_path = f'/checkouts/{checkout["id"]}/accept-evaluator'
    assert call(client, consent_path, auth=actors["outsider"]).status_code == 404
    assigned = expect(call(client, checkout_path, auth=customer, method="GET"))
    assert assigned["status"] == "assigned" and assigned["booking_id"] == accepted["booking_id"]
    assert bool(assigned["route"]) == routing_available

    async def save_old_snapshot(db):
        presence = await db.scalar(select(SearchPresence).where(SearchPresence.search_id == UUID(state["search_id"])))
        # A release may read an assignment JSON cached by an older process.
        presence.assignment = {**presence.assignment, "request": item}

    run(save_old_snapshot)
    confirmed = expect(call(client, "/evaluator/search", auth=other_session, method="GET"))["assignment"]
    assert confirmed["status"] == "assigned" and confirmed["route"] == assigned["route"]
    assert confirmed["request"]["position"] == exact and not confirmed["request"]["approximate"]
    assert expect(call(client, booking_path + "/journey", auth=token, method="GET"))["destination"] == exact
    blocked = call(client, "/evaluator/search/start", LOCATION, auth=other_session)
    assert blocked.status_code == 409 and blocked.json()["code"] == "EVALUATOR_HAS_ACTIVE_BOOKING"
    assert expect(call(client, consent_path, auth=customer)) == assigned
    journey_route = expect(call(client, booking_path + "/journey", auth=customer, method="GET"))["route"]
    assert (journey_route["distance_meters"] if journey_route else None) == (3500 if routing_available else None)
    assert call(client, active_path, method="GET").status_code == 401
    assert call(client, "/customer/realtime-ticket", auth=token).status_code == 403
    initial = expect(call(client, active_path, auth=customer, method="GET"))
    assert initial["flow"]["booking_id"] == accepted["booking_id"]
    assert initial["flow"]["status"] == "assigned"
    assert "location" not in initial["flow"]
    assert expect(call(client, active_path, auth=actors["outsider"], method="GET"))["flow"] is None
    ticket = expect(call(client, "/customer/realtime-ticket", auth=customer))["ticket"]
    with client.websocket_connect("/api/v1/evaluator/realtime") as wrong_scope:
        wrong_scope.send_json({"type": "authenticate", "ticket": ticket})
        assert wrong_scope.receive_json() == {"type": "error", "code": "INVALID_SOCKET_TICKET"}

    with ThreadPoolExecutor(max_workers=1) as pool, client.websocket_connect("/api/v1/customer/realtime") as socket:
        socket.send_json({"type": "authenticate", "ticket": ticket})
        assert pool.submit(socket.receive_json).result(timeout=7) == initial
        assert expect(call(client, booking_path + "/cancel-live", {}, auth=customer))["status"] == "cancelled"
        assert pool.submit(socket.receive_json).result(timeout=7) == {
            "type": "customer_snapshot", "flow": None, "reservations": [], "published_reports": [], "payment_reminders": [], "care_pending": [], "care_reminders": [], "latest_report": None,
        }

    with client.websocket_connect("/api/v1/customer/realtime") as replay:
        replay.send_json({"type": "authenticate", "ticket": ticket})
        assert replay.receive_json() == {"type": "error", "code": "INVALID_SOCKET_TICKET"}
    cancelled = expect(call(client, f"/checkouts/{checkout['id']}", auth=customer, method="GET"))
    assert cancelled["payment"]["status"] == "released"
    detail_path = f"/me/activity-checkouts/{checkout['id']}"
    detail = expect(call(client, detail_path, auth=customer, method="GET"))
    assert detail["status"] == "cancelled" and detail["booking_id"] == accepted["booking_id"]
    assert detail["vehicle_description"] == "Toyota RAV4 2021" and detail["meeting_address"] == address
    assert detail["location"] == exact
    assert detail["modality"] == "home" and detail["evaluator_name"]
    assert detail["amount_minor"] == cancelled["price"]["total_minor"]
    assert detail["cancellation"]["by"] == "customer" and detail["inspection_id"] is None
    assert call(client, detail_path, auth=actors["outsider"], method="GET").status_code == 404
    [summary] = expect(call(client, "/me/activity-checkouts", auth=customer, method="GET"))
    assert "meeting_address" not in summary and "location" not in summary
    assert expect(call(client, "/evaluator/search", auth=token, method="GET"))["assignment"] is None
    assert expect(call(client, "/evaluator/search", auth=other_session, method="GET"))["assignment"] is None


def test_flexible_evaluator_receives_live_offer_without_coverage_or_hours(live_home_market, monkeypatch):
    from app.roles.evaluator import service as realtime
    from app.roles.evaluator.schemas import DrivingRoute
    client, _, actors, slot, reviewers = live_home_market
    evaluator = next(iter(reviewers.values()))
    provider = expect(call(client, "/me/provider", auth=evaluator, method="GET"))
    config = {"market_id": slot["market_id"], "display_name": provider["display_name"], "accept_any_request": True}
    expect(call(client, "/me/provider", config, auth=evaluator, method="PUT"))
    assert call(client, f"/providers/{provider['id']}/coverage", auth=evaluator, method="DELETE").status_code == 204
    expect(call(client, "/me/availability", {"hours": []}, auth=evaluator, method="PUT"))

    async def route(origin, destination):
        return DrivingRoute(provider="mapbox", distance_meters=50_000, duration_seconds=3_000,
                            coordinates=[(origin.longitude, origin.latitude), (destination.longitude, destination.latitude)])

    monkeypatch.setattr(realtime, "shortest_driving_route", route)
    expect(call(client, "/evaluator/search/start", {"latitude": 18.82, "longitude": -70.1}, auth=evaluator))
    open_home_checkout(client, slot, actors["customer"])
    state = expect(call(client, "/evaluator/search", auth=evaluator, method="GET"))
    assert state["accept_any_request"] is True
    [offer] = state["requests"]
    assert offer["distance_meters"] > 10_000 and not offer["criteria_warnings"]
    booking = expect(call(client, f"/evaluator/requests/{offer['id']}/accept",
                          {"search_id": state["search_id"]}, auth=evaluator))
    assert booking["status"] == "assigned" and booking["route"]["distance_meters"] == 50_000


def test_strict_coverage_excludes_uncovered_and_distant_live_evaluators(live_home_market):
    client, _, actors, slot, reviewers = live_home_market
    uncovered, distant, nearby = (reviewers[f"reviewer-{index}"] for index in range(3))
    publish(client, actors, slot, "home", enforce_home_coverage=True, round_seconds=120, round_size=7)

    provider = expect(call(client, "/me/provider", auth=uncovered, method="GET"))
    expect(call(client, "/me/provider", {
        "market_id": slot["market_id"], "display_name": provider["display_name"], "accept_any_request": True,
    }, auth=uncovered, method="PUT"))
    assert call(client, f"/providers/{provider['id']}/coverage", auth=uncovered, method="DELETE").status_code == 204

    for token in (uncovered, nearby):
        expect(call(client, "/evaluator/search/start", LOCATION, auth=token))
    expect(call(client, "/evaluator/search/start", {"latitude": 19.45, "longitude": -70.7}, auth=distant))

    checkout = open_home_checkout(client, slot, actors["customer"])
    assert checkout["payment"]["mode"] == "simulated"
    for token in (uncovered, distant):
        state = expect(call(client, "/evaluator/search", auth=token, method="GET"))
        assert state["requests"] == []
    state = expect(call(client, "/evaluator/search", auth=nearby, method="GET"))
    assert len(state["requests"]) == 1


LOCATION = {"latitude": 18.49, "longitude": -69.93}
RULES = {
    "base_minor": 200_000, "variation_bps": 2000, "commission_bps": 1500, "service_minor": 12_000,
    "extras": {"scan": 3000}, "included_meters": 2000, "per_km_minor": 7000,
    "automatic_billable_meters": 4000, "tax_bps": 0, "processing_bps": 300, "processing_fixed_minor": 50,
    "cancellation_window_minutes": 30, "cancellation_fee_bps": 1000, "duration_minutes": 60,
    "now_lead_minutes": 10, "search_minutes": 20, "round_seconds": 20, "round_size": 2,
    "radii_km": [10, 20, 40], "required_capabilities": [],
    "weights": {"proximity": 3500, "reputation": 2000, "fulfillment": 1500, "availability": 1000,
                "experience": 1000, "fairness": 1000},
}


@pytest.fixture(autouse=True)
def simulator(runtime, monkeypatch):
    monkeypatch.setenv("PAYMENT_SIMULATION_ENABLED", "true")
    get_settings.cache_clear()


def policy_path(slot, mode):
    return "/admin/checkout-policies/{market_id}/{service_type_id}/{vehicle_class_id}/".format(**slot) + mode


def publish(client, actors, slot, mode, **changes):
    return expect(call(client, policy_path(slot, mode), {**RULES, **changes},
                       auth=actors["admin"], method="PUT"))


def confirm(client, checkout_id, actor, method="sim_approved", *, meeting_address=None):
    data = {"payment_method": method}
    if meeting_address is not None:
        data["meeting_address"] = meeting_address
    return call(client, f"/checkout-quotes/{checkout_id}/confirm", data, auth=actor)


def test_empty_automatic_search_expires_and_releases_the_authorization(live_home_market):
    client, run, actors, slot, _ = live_home_market

    async def unpublish_providers(db):
        await db.execute(update(Provider).values(active=False))

    run(unpublish_providers)
    checkout = open_home_checkout(client, slot, actors["customer"])
    assert checkout["status"] == "searching"
    assert checkout["payment"]["status"] == "authorized"
    assert checkout["price"]["total_minor"] == 226_000

    async def expire(db):
        row = await db.get_one(Checkout, UUID(checkout["id"]))
        row.deadline = row.next_action_at = now() - timedelta(seconds=1)

    run(expire)
    prepared = run(prepare_round)
    assert prepared is not None and prepared.candidates is None

    async def finish(db):
        assert await run_round(db, prepared)

    run(finish)
    status = expect(call(client, f"/checkouts/{checkout['id']}", method="GET", auth=actors["customer"]))
    assert status["status"] == "unfulfilled" and status["payment"]["status"] == "released"


def test_customer_test_cards_are_isolated_idempotent_and_usable_at_checkout(dispatch_market):
    client, _, actors, slot, _ = dispatch_market
    customer, outsider = actors["customer"], actors["outsider"]
    path = "/me/payment-methods/test-cards"
    catalog = expect(call(client, path, auth=customer, method="GET"))
    [visa] = [card for card in catalog if card["brand"] == "visa"]
    card_id = visa["id"]
    assert call(client, path, {"id": card_id, "number": visa["number"]}, auth=customer).status_code == 422
    assert call(client, path, {"id": card_id}, auth=actors["independent"]).status_code == 403
    publish(client, actors, slot, "home")
    data = {**slot, "modality": "home", "channel": "automatic", "timing": "scheduled", "location": LOCATION}
    quote = expect(call(client, "/checkout-quotes", data, auth=customer), 201)
    assert confirm(client, quote["id"], customer, card_id).status_code == 404
    for _ in range(2):
        saved = expect(call(client, path, {"id": card_id}, auth=customer))
        assert saved == {key: value for key, value in visa.items() if key != "number"}
    methods = "/me/payment-methods"
    own = expect(call(client, methods, auth=customer, method="GET"))
    other = expect(call(client, methods, auth=outsider, method="GET"))
    assert [method for method in own if method["id"] == card_id] == [saved]
    assert all(method["id"] != card_id for method in other)
    result = expect(confirm(client, quote["id"], customer, card_id), 201)
    assert result["payment"]["mode"] == "simulated"
    payment_path = f"/me/activity-checkouts/{quote['id']}/payment"
    response = call(client, payment_path, auth=customer, method="GET")
    detail = expect(response)
    assert response.headers["Cache-Control"] == "private, no-store"
    assert (detail["status"], detail["method_brand"], detail["method_last4"]) == ("authorized", "visa", visa["last4"])
    assert detail["reference"] == result["payment"]["reference"]
    assert visa["number"] not in response.text and card_id not in response.text
    assert [movement["kind"] for movement in detail["movements"]] == ["authorization"]
    assert detail["receipt_available"] is False
    unavailable = call(client, payment_path + "/receipt", auth=customer, method="GET")
    assert unavailable.status_code == 409 and unavailable.json()["code"] == "PAYMENT_RECEIPT_UNAVAILABLE"
    for route in (payment_path, payment_path + "/receipt"):
        assert call(client, route, method="GET").status_code == 401
        assert call(client, route, auth=outsider, method="GET").status_code == 404
        assert call(client, route, auth=actors["independent"], method="GET").status_code == 403


def inbox(client, actors):
    results = {}
    for name, token in actors.items():
        rows = expect(call(client, "/me/checkout-offers", method="GET", auth=token))
        if rows:
            [results[name]] = rows
    return results


def test_retry_after_lost_confirmation_preserves_payment_and_address(dispatch_market):
    client, run, actors, slot, _ = dispatch_market
    customer = actors["customer"]
    publish(client, actors, slot, "home")
    address = "Av. Winston Churchill 115"
    data = {**slot, "modality": "home", "channel": "automatic", "timing": "scheduled",
            "location": LOCATION, "meeting_address": address}
    quote = expect(call(client, "/checkout-quotes", data, auth=customer), 201)
    path = f"/checkouts/{quote['id']}"
    assert call(client, path, method="GET", auth=customer).status_code == 404
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: confirm(client, quote["id"], customer), range(2)))
    assert sorted(response.status_code for response in responses) == [200, 201]
    recovered = expect(call(client, path, method="GET", auth=customer))
    assert recovered["meeting_address"] == address
    assert all(response.json()["payment"] == recovered["payment"] for response in responses)
    assert call(client, path, method="GET", auth=actors["outsider"]).status_code == 404

    abandoned = expect(call(client, "/checkout-quotes", data, auth=customer), 201)

    async def verify(db):
        checkout_id = UUID(quote["id"])
        entries = list(await db.scalars(select(PaymentEntry.kind).where(PaymentEntry.checkout_id == checkout_id)))
        assert entries == ["authorization"]
        assert "meeting_address" not in (await db.get_one(CheckoutQuote, checkout_id)).details
        waiting = await db.get_one(CheckoutQuote, UUID(abandoned["id"]))
        waiting.expires_at = now() - timedelta(seconds=1)
        await db.flush()
        await purge_expired_quote_addresses(db)
        await db.refresh(waiting)
        assert "meeting_address" not in waiting.details

    run(verify)


def test_automatic_first_acceptance_and_reassignment_keep_one_authorization(dispatch_market):
    client, run, actors, slot, reviewers = dispatch_market
    customer = actors["customer"]
    publish(client, actors, slot, "home", round_seconds=120)
    data = {**slot, "modality": "home", "channel": "automatic", "timing": "scheduled",
            "location": LOCATION, "extras": ["scan"]}
    quote = expect(call(client, "/checkout-quotes", data, auth=customer), 201)
    assert quote["price"]["total_minor"] == 229_000
    assert inbox(client, reviewers) == {}
    assert confirm(client, quote["id"], customer, "sim_declined").status_code == 402
    assert inbox(client, reviewers) == {}
    # Publishing a new revision cannot change the amount already shown.
    assert publish(client, actors, slot, "home", base_minor=250_000)["version"] == 2
    checkout = expect(confirm(client, quote["id"], customer), 201)
    assert checkout["status"] == "searching" and checkout["payment"]["amount_minor"] == 229_000
    assert datetime.fromisoformat(checkout["assignment_deadline"]) == datetime.fromisoformat(quote["starts_at"])
    assert expect(confirm(client, quote["id"], customer)) == checkout
    assert confirm(client, quote["id"], actors["outsider"]).status_code == 404
    appointments_path = "/me/scheduled-checkouts"
    [pending] = expect(call(client, appointments_path, auth=customer, method="GET"))
    assert pending["status"] == "pending" and pending["id"] == quote["id"] and pending["booking_id"] is None
    assert pending["amount_minor"] == quote["price"]["total_minor"]
    assert expect(call(client, appointments_path, auth=actors["outsider"], method="GET")) == []
    assert expect(call(client, "/me/active-flow", auth=customer, method="GET")) is None
    assert expect(call(client, "/me/pending-checkouts", auth=customer, method="GET")) == []
    duplicate = expect(call(client, "/checkout-quotes", data, auth=customer), 201)
    assert confirm(client, duplicate["id"], customer).status_code == 409
    offers = inbox(client, reviewers)
    assert len(offers) > 2
    first, second = tuple(offers)[:2]
    [available] = expect(call(client, "/evaluator/scheduled-checkout-offers", auth=reviewers[first], method="GET"))
    assert available["id"] == offers[first]["id"] and available["booking_id"] is None
    assert "location" not in available
    assert "destination" not in offers[first] and "location" not in offers[first]
    assert offers[first]["distance_meters"] == 3500 and offers[first]["provider_net_minor"] == 187_000
    path = lambda handle: f"/checkout-offers/{offers[handle]['id']}"
    assert call(client, path(first) + "/accept", auth=actors["outsider"]).status_code == 404

    def accept(handle):
        return call(client, path(handle) + "/accept", auth=reviewers[handle])

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = dict(zip((first, second), pool.map(accept, (first, second))))
    assert sorted(response.status_code for response in responses.values()) == [200, 409], [
        response.json() for response in responses.values()
    ]
    winner = next(name for name, response in responses.items() if response.status_code == 200)
    booking = expect(responses[winner])
    [assigned] = expect(call(client, appointments_path, auth=customer, method="GET"))
    assert assigned["booking_id"] == booking["booking_id"] and assigned["status"] == "assigned"
    [owned] = expect(call(client, "/evaluator/scheduled-checkout-offers?assigned=true", auth=reviewers[winner], method="GET"))
    assert owned["booking_id"] == booking["booking_id"] and owned["status"] == "accepted"
    assert expect(accept(winner)) == booking
    assert expect(call(client, f"/bookings/{booking['booking_id']}", auth=reviewers[winner],
                       method="GET"))["quote"]["total_minor"] == 229_000

    expect(call(client, path(winner) + "/withdraw", auth=reviewers[winner]))
    assert expect(call(client, f"/bookings/{booking['booking_id']}", auth=reviewers[winner],
                       method="GET"))["status"] == "cancelled"
    assert expect(call(client, "/evaluator/scheduled-checkout-offers?assigned=true",
                       auth=reviewers[winner], method="GET")) == []
    updated = inbox(client, reviewers)
    assert winner not in updated and updated
    replacement = next(iter(updated))
    new_booking = expect(call(client, f"/checkout-offers/{updated[replacement]['id']}/accept",
                              auth=reviewers[replacement]))
    assert new_booking["booking_id"] != booking["booking_id"]
    current = expect(call(client, f"/checkouts/{quote['id']}", auth=customer, method="GET"))
    assert current["payment"] == checkout["payment"]

    ended = expect(call(client, f"/checkouts/{quote['id']}/cancel", auth=customer))
    assert ended["payment"]["status"] == "released"
    [cancelled] = expect(call(client, appointments_path, auth=customer, method="GET"))
    assert cancelled["status"] == "cancelled"
    assert expect(call(client, f"/checkouts/{quote['id']}/cancel", auth=customer)) == ended

    later = (datetime.fromisoformat(quote["starts_at"]) + timedelta(days=7)).isoformat()
    later_quote = expect(call(client, "/checkout-quotes", {**data, "starts_at": later}, auth=customer), 201)
    expect(confirm(client, later_quote["id"], customer), 201)

    async def reverse_creation_order(db):
        original = await db.get(Checkout, UUID(quote["id"]))
        recent = await db.get(Checkout, UUID(later_quote["id"]))
        recent.created_at = original.created_at - timedelta(minutes=1)
        authorization = await db.get(PaymentEntry, (recent.id, "authorization"))
        authorization.created_at = recent.created_at

    run(reverse_creation_order)
    activity = "/me/activity-checkouts?limit=1"
    [first_page] = expect(call(client, activity, auth=customer, method="GET"))
    assert first_page["id"] == later_quote["id"]
    [next_page] = expect(call(client, f"{activity}&before={first_page['id']}", auth=customer, method="GET"))
    assert next_page["id"] == quote["id"]

    history = f"{activity}&updated_at_desc=true"
    [latest] = expect(call(client, history, auth=customer, method="GET"))
    assert latest["id"] == quote["id"] and latest["vehicle_category"]
    assert latest["payment_summary"]["status"] == "released"
    assert latest["payment_summary"]["captured_minor"] == 0
    path = f"/me/activity-checkouts/{quote['id']}/payment"
    released = expect(call(client, path, auth=customer, method="GET"))
    assert released["status"] == "released" and released["captured_minor"] == 0
    assert released["receipt_available"] is False and released["booking_id"] == new_booking["booking_id"]
    assert {row["kind"] for row in released["movements"]} == {"authorization", "release"}
    assert call(client, path + "/receipt", auth=customer, method="GET").status_code == 409
    [earlier] = expect(call(client, f"{history}&before={latest['id']}", auth=customer, method="GET"))
    assert earlier["id"] == later_quote["id"]
    assert datetime.fromisoformat(latest["updated_at"]) > datetime.fromisoformat(earlier["updated_at"])


def scheduled_offer(client, actors, slot, reviewers):
    publish(client, actors, slot, "home", round_seconds=120)
    quote = expect(call(client, "/checkout-quotes", {
        **slot, "modality": "home", "channel": "automatic", "timing": "scheduled", "location": LOCATION,
    }, auth=actors["customer"]), 201)
    expect(confirm(client, quote["id"], actors["customer"]), 201)
    name, offer = next(iter(inbox(client, reviewers).items()))
    return quote["id"], f"/checkout-offers/{offer['id']}", reviewers[name]


@pytest.mark.parametrize("answer", ["accept", "decline"])
def test_answering_an_offer_waits_for_the_customer_without_holding_the_checkout(dispatch_market, answer):
    client, run, actors, slot, reviewers = dispatch_market
    checkout_id, offer_path, evaluator = scheduled_offer(client, actors, slot, reviewers)

    async def owner(db):
        return (await db.get_one(CheckoutQuote, UUID(checkout_id))).customer_id

    response = company_tests.respond_while_customer_is_held(
        run, run(owner), select(Checkout.id).where(Checkout.id == UUID(checkout_id)),
        lambda: call(client, f"{offer_path}/{answer}", auth=evaluator))
    assert response.status_code == 200


def test_customer_cancellation_racing_an_acceptance_always_cancels(dispatch_market):
    client, run, actors, slot, reviewers = dispatch_market
    checkout_id, offer_path, evaluator = scheduled_offer(client, actors, slot, reviewers)

    with ThreadPoolExecutor(max_workers=2) as pool:
        acceptance = pool.submit(call, client, f"{offer_path}/accept", auth=evaluator)
        cancellation = pool.submit(call, client, f"/checkouts/{checkout_id}/cancel", auth=actors["customer"])
        assert acceptance.result().status_code in {200, 409}
        assert expect(cancellation.result())["status"] == "cancelled"

    async def inspect(db):
        blocks = (await db.scalars(select(CalendarBlock).where(CalendarBlock.source == "booking"))).all()
        assert all(block.status == "cancelled" for block in blocks)
    run(inspect)


def test_scheduled_center_waits_for_provider_and_releases_if_unassigned(dispatch_market, monkeypatch):
    from app.modules.checkout.services import fulfillment

    client, run, actors, slot, reviewers = dispatch_market
    customer = actors["customer"]
    publish(client, actors, slot, "center")
    data = {**slot, "modality": "center", "channel": "direct", "timing": "scheduled", "location": LOCATION}
    available = expect(call(client, "/checkout-search", data, auth=customer))
    choice = next(option for option in available["options"] if option["provider_name"] in reviewers)
    quote = expect(call(client, "/checkout-quotes", choice["quote_input"], auth=customer), 201)
    pending = expect(confirm(client, quote["id"], customer), 201)
    assert pending["booking_id"] is None and pending["payment"]["status"] == "authorized"
    provider = reviewers[choice["provider_name"]]
    [offer] = expect(call(client, "/evaluator/scheduled-checkout-offers", auth=provider, method="GET"))
    assert not offer["can_withdraw"]
    assert expect(call(client, f"/evaluator/scheduled-checkout-offers?after={offer['id']}",
                       auth=provider, method="GET")) == []
    monkeypatch.setattr(fulfillment, "now", lambda: datetime.fromisoformat(quote["starts_at"]) + timedelta(seconds=1))
    assert run(run_round)
    [ended] = expect(call(client, "/me/scheduled-checkouts", auth=customer, method="GET"))
    assert ended["status"] == "unfulfilled"
    assert expect(call(client, f"/checkouts/{quote['id']}", auth=customer, method="GET"))["payment"]["status"] == "released"
    assert expect(call(client, "/bookings", auth=customer, method="GET")) == []


def test_automatic_now_exhausts_rounds_and_releases_hold(dispatch_market):
    client, run, actors, slot, reviewers = dispatch_market
    all_day = [{"weekday": day, "start_minute": 0, "end_minute": 1440} for day in range(7)]

    async def extend(db):
        await db.execute(update(Availability).values(hours=all_day))
        await db.execute(update(RateVersion).where(RateVersion.rate_id.in_(
            select(ProviderRate.id).where(ProviderRate.modality == "center"),
        )).values(base_minor=200_000))
        centers = (await db.scalars(select(Center).order_by(Center.id))).all()
        for center, latitude in zip(centers, [18.49, 18.50, 18.62, 18.63, 18.73, 18.74, 18.75], strict=True):
            center.hours = all_day
            center.latitude = latitude
        await db.execute(update(Market).values(timezone=local_noon_timezone()))
    run(extend)
    publish(client, actors, slot, "center")
    data = {**slot, "starts_at": None, "modality": "center", "channel": "automatic",
            "timing": "now", "location": LOCATION}
    quote = expect(call(client, "/checkout-quotes", data, auth=actors["customer"]), 201)
    assert now() < datetime.fromisoformat(quote["starts_at"]) < now() + timedelta(minutes=11)
    for token in reviewers.values():
        expect(call(client, "/evaluator/search/start", LOCATION, auth=token))
    expect(confirm(client, quote["id"], actors["customer"]), 201)
    seen = set()
    for min_km, max_km in ((0, 10), (10, 20), (20, 40), (20, 40)):
        current = inbox(client, reviewers)
        assert current and not set(current) & seen
        seen.update(current)
        assert all(min_km * 1000 <= row["distance_meters"] <= max_km * 1000 for row in current.values())

        async def expire(db):
            checkout = await db.get(Checkout, UUID(quote["id"]))
            checkout.next_action_at = now() - timedelta(seconds=1)
            await db.execute(update(CheckoutOffer).where(CheckoutOffer.status == "offered",
                             CheckoutOffer.checkout_id == checkout.id).values(expires_at=checkout.next_action_at))
            assert await run_round(db)
        run(expire)
    assert len(seen) == 7
    final = expect(call(client, f"/checkouts/{quote['id']}", auth=actors["customer"], method="GET"))
    assert final["status"] == "unfulfilled" and final["payment"]["status"] == "released"
    [history] = expect(call(client, "/me/activity-checkouts", auth=actors["customer"], method="GET"))
    assert (history["id"], history["status"], history["timing"]) == (quote["id"], "unfulfilled", "now")
    detail = expect(call(client, f"/me/activity-checkouts/{quote['id']}", auth=actors["customer"], method="GET"))
    assert detail["status"] == "unfulfilled" and detail["booking_id"] is None and detail["center"] is None


@pytest.mark.parametrize(("mode", "fee", "operation"), [
    ("dlocal_go_sandbox", 0, "release"),
    ("paypal_sandbox", 5000, "cancellation_fee"),
])
def test_activity_keeps_pending_gateway_operation_until_confirmation(live_home_market, mode, fee, operation):
    client, run, actors, slot, _ = live_home_market
    customer = actors["customer"]
    confirmed = open_home_checkout(client, slot, customer)
    checkout_id = UUID(confirmed["id"])
    resource = f"/me/activity-checkouts/{checkout_id}"

    async def use_hosted_order(db):
        row = await db.get(Payment, checkout_id)
        row.mode = mode
        order = {"quote_id": checkout_id, "order_id": "hosted-test", "approval_url": "https://example.test/",
                 "release_due_at": now() + timedelta(minutes=5)}
        if mode == "paypal_sandbox":
            db.add(PayPalSandboxOrder(**order, dop_per_usd=60, usd_minor=5000))
        else:
            db.add(DLocalGoSandboxOrder(**order, amount_minor=row.amount_minor))

    async def schedule_release(db):
        await payment.release(db, await db.get_one(Payment, checkout_id), fee)

    async def confirm_release(db):
        payment.apply_release(db, await db.get_one(Payment, checkout_id), fee)

    def read_payment():
        detail = expect(call(client, resource + "/payment", auth=customer, method="GET"))
        activity = expect(call(client, resource, auth=customer, method="GET"))["payment_summary"]
        assert detail["pending_operation"] == activity["pending_operation"]
        return detail

    run(use_hosted_order)
    assert read_payment()["pending_operation"] is None
    run(schedule_release)
    pending = read_payment()
    assert pending["status"] == "authorized" and pending["pending_operation"] == operation
    assert not pending["receipt_available"]
    run(confirm_release)
    final = read_payment()
    assert final["status"] == ("captured" if fee else "released") and final["pending_operation"] is None
    assert final["captured_minor"] == fee and final["receipt_available"] == bool(fee)
    receipt = call(client, resource + "/payment/receipt", auth=customer, method="GET")
    assert receipt.status_code == (200 if fee else 409)
    if fee:
        assert receipt.content.startswith(b"%PDF-")


@pytest.mark.parametrize(("modality", "replacement_online"), [("home", True), ("home", False), ("center", True)])
def test_live_dispatch_resumes_after_evaluator_cancels(live_home_market, modality, replacement_online):
    client, run, actors, slot, reviewers = live_home_market
    customer, outsider = actors["customer"], actors["outsider"]
    first, second = tuple(reviewers)[:2]
    model_id = uuid4()

    async def prepare(db):
        category = await db.get_one(VehicleClass, UUID(slot["vehicle_class_id"]))
        db.add(VehicleModel(id=model_id, make="Mazda", model="CX-9", category_code=category.code,
                            priority=0, search_text="mazda cx 9"))
        if modality == "center":
            all_day = [{"weekday": day, "start_minute": 0, "end_minute": 1440} for day in range(7)]
            await db.execute(update(Center).values(**LOCATION, hours=all_day))
            await db.execute(update(RateVersion).where(RateVersion.rate_id.in_(
                select(ProviderRate.id).where(ProviderRate.modality == "center"),
            )).values(base_minor=200_000))

    run(prepare)
    if modality == "center":
        publish(client, actors, slot, "center", round_seconds=120)
    quote = expect(call(client, "/checkout-quotes", {
        **slot, "starts_at": None, "modality": modality, "channel": "automatic", "timing": "now", "location": LOCATION,
        "vehicle_model_id": str(model_id), "vehicle_year": 2021,
    }, auth=customer), 201)
    checkout_id = quote["id"]
    checkout_path = f"/checkouts/{checkout_id}"
    opened = expect(confirm(client, checkout_id, customer, meeting_address="Av. Winston Churchill 115"), 201)
    assert opened["status"] == "searching" and not inbox(client, reviewers)

    def dispatch_from_worker(*, expired=False):
        async def tick(db):
            checkout = await db.get_one(Checkout, UUID(checkout_id))
            checkout.next_action_at = now() - timedelta(seconds=1)
            if expired:
                checkout.deadline = checkout.next_action_at
            await db.flush()
            assert await run_round(db)
        run(tick)

    expect(call(client, "/evaluator/search/start", LOCATION, auth=reviewers[first]))
    # The customer has no open connection while the worker sends out offers.
    dispatch_from_worker()
    pending = expect(call(client, "/customer/active-state", method="GET", auth=customer))["flow"]
    assert pending["checkout_id"] == checkout_id and pending["status"] == "searching"
    offers = inbox(client, reviewers)
    assert set(offers) == {first}
    original = expect(call(client, f"/checkout-offers/{offers[first]['id']}/accept", auth=reviewers[first]))["booking_id"]

    async def elapsed_slot(db):
        checkout = await db.get_one(Checkout, UUID(checkout_id))
        checkout.deadline = now() - timedelta(minutes=1)
        stored_quote = await db.get_one(CheckoutQuote, checkout.id)
        stored_quote.starts_at = checkout.deadline
    run(elapsed_slot)

    journey_url = f"/bookings/{original}/journey"
    cancel_url = f"/bookings/{original}/cancel-live"
    assert call(client, cancel_url, {}, auth=outsider).status_code == 404
    cancelled = expect(call(client, cancel_url, {"reason": "Imprevisto"}, auth=reviewers[first]))
    assert cancelled["status"] == "cancelled" and cancelled["replacement_checkout_id"] is None
    assert expect(call(client, cancel_url, {}, auth=reviewers[first]))["status"] == "cancelled"
    old_journey = expect(call(client, journey_url, method="GET", auth=customer))
    assert old_journey["replacement_checkout_id"] == checkout_id and old_journey["destination"] is None

    resumed = expect(call(client, checkout_path, method="GET", auth=customer))
    assert resumed["replacing"] and resumed["status"] == "searching" and resumed["booking_id"] is None
    assert resumed["payment"] == opened["payment"]
    flow = expect(call(client, "/customer/active-state", method="GET", auth=customer))["flow"]
    assert flow["checkout_id"] == checkout_id and flow["replacing"] and flow["booking_id"] is None
    assert not inbox(client, reviewers)

    async def cancelled_assignment(db):
        booking = await db.get_one(Booking, UUID(original))
        block = await db.get_one(CalendarBlock, booking.calendar_block_id)
        return block.evaluator_id, booking.request_id

    evaluator_id, request_id = run(cancelled_assignment)
    review_path = f"/admin/evaluators/{evaluator_id}/cancellation-history"
    assert call(client, review_path, method="GET", auth=customer).status_code == 403
    history = expect(call(client, review_path, method="GET", auth=actors["admin"]))
    [incident] = history["cancellations"]
    assert history["recommendation"] == "insufficient_sample" and incident["reason"] == "Imprevisto"
    assert call(client, f"/admin/inspection-requests/{request_id}/cancellation-review",
                {"excused": True, "reason": "Emergencia validada"}, method="PUT", auth=actors["admin"]).status_code == 204
    reviewed = expect(call(client, review_path, method="GET", auth=actors["admin"]))["cancellations"][0]
    assert reviewed["review"]["excused"] and not reviewed["counts"]

    if replacement_online:
        expect(call(client, "/evaluator/search/start", LOCATION, auth=reviewers[second]))
        dispatch_from_worker()
        replacement_offers = inbox(client, reviewers)
        assert set(replacement_offers) == {second}
        replacement = expect(call(client, f"/checkout-offers/{replacement_offers[second]['id']}/accept",
                                  auth=reviewers[second]))["booking_id"]
        assert replacement != original
        assert expect(call(client, cancel_url, {}, auth=reviewers[first]))["status"] == "cancelled"
        assigned = expect(call(client, checkout_path, method="GET", auth=customer))
        assert assigned["status"] == "assigned" and assigned["booking_id"] == replacement
        assert assigned["payment"] == opened["payment"]
        snapshot = expect(call(client, "/customer/active-state", method="GET", auth=customer))["flow"]
        assert snapshot["booking_id"] == replacement and not snapshot["replacing"]
    else:
        dispatch_from_worker(expired=True)
        ended = expect(call(client, checkout_path, method="GET", auth=customer))
        assert ended["status"] == "unfulfilled" and ended["payment"]["status"] == "released"
        assert ended["payment"]["reference"] == opened["payment"]["reference"]
        assert ended["schedule_retry"]["vehicle"]["id"] == str(model_id) and ended["schedule_retry"]["year"] == 2021
        assert ended["location"] == LOCATION and ended["meeting_address"] == "Av. Winston Churchill 115"
        assert expect(call(client, "/customer/active-state", method="GET", auth=customer))["flow"] is None


def test_direct_company_capture_reconciliation_settlement_and_refund(company_offer, monkeypatch):
    client, run, ids, actors, company_id, local, _, rates = company_offer

    async def market_id(db):
        return str((await db.get(Provider, UUID(local["provider_id"]))).market_id)

    slot = {**local, "market_id": run(market_id)}
    customer, admin, owner = (actors[role] for role in ("customer", "admin", "owner"))
    [listed] = expect(call(client, f"/providers?market_id={slot['market_id']}&kind=company", method="GET", auth=customer))
    assert listed["id"] == slot["provider_id"]
    publish(client, actors, slot, "center")
    assert call(client, rates + "/center", {"base_minor": 300_000}, auth=owner, method="PUT").status_code == 422
    options = {key: value for key, value in slot.items() if key not in {"center_id", "provider_id"}}
    options.update(timing="scheduled", location=LOCATION)
    [offer] = expect(call(client, "/checkout-options", options, auth=customer))
    assert offer["available_evaluators"] == 2 and offer["price"]["total_minor"] == 222_000
    independent = actors["independent"]
    shop = expect(call(client, "/me/provider", {
        "market_id": slot["market_id"], "display_name": "Independent",
    }, method="PUT", auth=independent))
    expect(call(client, f"/providers/{shop['id']}/centers", {
        **catalog_tests.center_fields(slot["service_type_id"]), **LOCATION,
    }, auth=independent), 201)
    expect(call(client, f"/providers/{shop['id']}/rates/{slot['service_type_id']}/{slot['vehicle_class_id']}/center",
                {"base_minor": 200_000}, method="PUT", auth=independent))
    expect(call(client, "/me/availability", {"hours": catalog_tests.HOURS}, method="PUT", auth=independent))
    publish(client, actors, slot, "center", radii_km=[1, 20, 40])
    criteria = {**options, "channel": "direct"}
    unfiltered = expect(call(client, "/checkout-search", criteria, auth=customer))
    assert unfiltered["stage"] == "exact" and unfiltered["options"][0]["provider_id"] == shop["id"]
    filtered = expect(call(client, "/checkout-search", {**criteria, "company_only": True}, auth=customer))
    assert filtered["stage"] == "wider_radius"
    [choice] = filtered["options"]
    assert choice["company_id"] == company_id and choice["center_id"] == slot["center_id"]
    slots_path = f"/providers/{listed['id']}/checkout-slots"
    starts = datetime.fromisoformat(slot["starts_at"])
    slot_query = {key: criteria[key] for key in ("market_id", "service_type_id", "vehicle_class_id", "modality", "location")}
    slot_query.update(center_id=slot["center_id"], day=starts.date().isoformat())
    company_slots = expect(call(client, slots_path, slot_query, auth=customer))
    assert starts in map(datetime.fromisoformat, company_slots["starts_at"])
    assert expect(call(client, slots_path, {**slot_query, "center_id": str(uuid4())}, auth=customer))["starts_at"] == []
    quote = expect(call(client, "/checkout-quotes", choice["quote_input"], auth=customer), 201)
    assert confirm(client, quote["id"], customer, "sim_declined").status_code == 402
    checkout = expect(confirm(client, quote["id"], customer), 201)
    assert checkout["status"] == "awaiting_assignment"
    request_path = f"/inspection-requests/{checkout['request_id']}"
    pending = expect(call(client, request_path, method="GET", auth=customer))
    assert pending["status"] == "awaiting_assignment" and pending["evaluator"] is None
    assert call(client, request_path, method="GET", auth=actors["outsider"]).status_code == 404
    payment_path = f"/admin/simulated-payments/{checkout['id']}"
    assert call(client, payment_path, auth=owner, method="GET").status_code == 403
    booking = expect(call(client, f"/companies/{company_id}/inspection-requests/{checkout['request_id']}/assign",
                          {"evaluator_id": str(ids["team"])}, auth=owner), 201)
    assert expect(call(client, f"/checkouts/{checkout['id']}", auth=customer,
                       method="GET"))["status"] == "assigned"
    assert call(client, f"/bookings/{booking['id']}/inspection/start", auth=actors["team"]).status_code == 409
    updated_slots = expect(call(client, slots_path, slot_query, auth=customer))
    assert starts not in map(datetime.fromisoformat, updated_slots["starts_at"])
    updated = expect(call(client, request_path, method="GET", auth=customer))
    assert updated["status"] == "confirmed" and updated["evaluator"]["id"] == str(ids["team"])
    assert expect(call(client, "/inspection-requests", method="GET", auth=customer)) == [updated]
    service_path = f"/admin/service-types/{local['service_type_id']}/inspection-templates"
    expect(call(client, service_path, {"title": "Prueba", "required_photos": 0,
        "fields": [{"key": "brakes", "label": "Frenos", "kind": "check"}]}, auth=admin))
    scheduled = datetime.fromisoformat(slot["starts_at"]) + timedelta(seconds=1)
    monkeypatch.setattr(inspection, "now", lambda: scheduled)
    inspection_id = expect(call(client, f"/bookings/{booking['id']}/inspection/start", auth=actors["team"]), 201)["id"]
    endpoint = f"/inspections/{inspection_id}"
    expect(call(client, endpoint, {"revision": 1, "answers": {"brakes": {"value": "pass"}}},
                method="PATCH", auth=actors["team"]))
    submit = lambda: call(client, endpoint + "/submit", {"revision": 2}, auth=actors["team"])
    expect(submit())
    expect(submit())
    captured = expect(call(client, payment_path, auth=admin, method="GET"))
    assert captured["status"] == "captured" and captured["captured_minor"] == 222_000
    assert [row["kind"] for row in captured["entries"]] == ["authorization", "capture"]
    customer_payment_path = f"/me/activity-checkouts/{checkout['id']}/payment"
    customer_payment = expect(call(client, customer_payment_path, auth=customer, method="GET"))
    assert customer_payment["receipt_available"] is True and customer_payment["booking_id"] == booking["id"]
    assert (customer_payment["method_brand"], customer_payment["method_last4"]) == ("visa", "4242")
    receipt_path = customer_payment_path + "/receipt"
    receipt = call(client, receipt_path, auth=customer, method="GET")
    assert receipt.status_code == 200 and receipt.headers["Content-Type"] == "application/pdf"
    assert receipt.headers["Cache-Control"] == "private, no-store"
    assert receipt.headers["Content-Language"] == "es"
    assert receipt.headers["Content-Disposition"].startswith('attachment; filename="chequeao-pago-prueba-')
    receipt_pdf = PdfReader(BytesIO(receipt.content))
    assert receipt_pdf.metadata.author == "CHEQUEAO"
    assert receipt_pdf.pages[0].images
    receipt_text = receipt_pdf.pages[0].extract_text()
    assert "Comprobante de pago de prueba" in receipt_text and "DOP 2,220.00" in receipt_text
    assert "Visa terminada en 4242" in receipt_text and captured["reference"].upper() in receipt_text
    assert "Reembolsado" not in receipt_text
    english_receipt = call(client, receipt_path + "?language=en", auth=customer, method="GET")
    assert english_receipt.status_code == 200 and english_receipt.headers["Content-Language"] == "en"
    assert english_receipt.headers["Content-Disposition"].startswith('attachment; filename="chequeao-test-payment-')
    english_text = PdfReader(BytesIO(english_receipt.content)).pages[0].extract_text()
    assert "Test payment receipt" in english_text and "DOP 2,220.00" in english_text
    assert "Visa ending in 4242" in english_text and captured["reference"].upper() in english_text
    assert call(client, receipt_path + "?language=fr", auth=customer, method="GET").status_code == 422
    assert call(client, receipt_path, auth=actors["outsider"], method="GET").status_code == 404
    expect(call(client, f"/bookings/{booking['id']}/inspection-rating", {"stars": 5}, auth=customer, method="PUT"), 201)
    public = expect(call(client, f"/providers/{listed['id']}/profile", method="GET", auth=customer))
    assert public["rating"] == 5 and public["rating_count"] == 1
    directory = f"/provider-directory?market_id={slot['market_id']}&kind=company"
    [card] = expect(call(client, directory, method="GET", auth=customer))["items"]
    assert card["id"] == listed["id"] and card["rating"] == 5 and card["rating_count"] == 1
    assert card["photo"] is None and card["city"] is None
    assert [item["id"] for item in expect(call(client, directory + "&min_rating=5", method="GET"))["items"]] == [listed["id"]]
    reconciliation = {"reference": captured["reference"], "currency": "DOP", "captured_minor": 222_000}
    assert call(client, payment_path + "/reconcile", {**reconciliation, "captured_minor": 5},
                auth=admin).status_code == 409
    expect(call(client, payment_path + "/reconcile", reconciliation, auth=admin))
    provider = slot["provider_id"]
    payout = f"/admin/providers/{provider}/simulated-settlements/DOP"
    balance = f"/providers/{provider}/simulated-balance/DOP"
    assert expect(call(client, balance, method="GET", auth=owner))["pending_minor"] == 178_500
    summary = f"/companies/{company_id}/summary"
    assert expect(call(client, summary, method="GET", auth=owner))["income_this_week_minor"] == 178_500
    by_day = expect(call(client, summary, method="GET", auth=owner))["income_by_day_minor"]
    assert len(by_day) == 7 and sum(by_day) == 178_500
    payments = f"/companies/{company_id}/payments"
    assert call(client, payments, method="GET", auth=actors["team"]).status_code == 403
    assert call(client, payments, method="GET", auth=customer).status_code == 404
    week = expect(call(client, payments, method="GET", auth=owner))
    [paid] = week["payments"]
    assert not week["has_earlier"] and date.fromisoformat(week["week_start"]).weekday() == 0
    assert paid["kind"] == "evaluation" and paid["amount_minor"] == 178_500 and paid["request_id"] == checkout["request_id"]
    assert paid["evaluator"]["id"] == str(ids["team"]) and paid["customer_name"] and paid["service_name"]
    assert paid["base_minor"] + paid["travel_minor"] + paid["extras_minor"] - paid["commission_minor"] == 178_500
    assert paid["commission_minor"] > 0
    monday = date.fromisoformat(week["week_start"])
    following = expect(call(client, f"{payments}?week={monday + timedelta(days=9)}", method="GET", auth=owner))
    assert following["has_earlier"] and following["payments"] == [] and following["week_start"] == str(monday + timedelta(days=7))
    assert expect(call(client, payout, auth=admin), 201)["amount_minor"] == 178_500
    assert call(client, payout, auth=admin).status_code == 409
    assert expect(call(client, balance, method="GET", auth=owner))["pending_minor"] == 0
    assert expect(call(client, summary, method="GET", auth=owner))["income_this_week_minor"] == 178_500
    expect(call(client, payment_path + "/refund", auth=admin))
    assert expect(call(client, summary, method="GET", auth=owner))["income_this_week_minor"] == 0
    returned = expect(call(client, payments, method="GET", auth=owner))["payments"]
    assert sorted((row["kind"], row["amount_minor"]) for row in returned) == [("evaluation", 178_500), ("refund", -178_500)]
    expect(call(client, payment_path + "/refund", auth=admin))
    refunded = expect(call(client, payment_path, auth=admin, method="GET"))
    assert refunded["status"] == "refunded"
    assert {row["kind"] for row in refunded["entries"]} == {
        "authorization", "capture", "settlement", "payout_reversal", "refund",
    }
    assert sum(row["processor_minor"] for row in refunded["entries"]) == 0
    detail = expect(call(client, f"/me/activity-checkouts/{checkout['id']}", auth=customer, method="GET"))
    customer_payment = expect(call(client, customer_payment_path, auth=customer, method="GET"))
    refund_movement = next(row for row in customer_payment["movements"] if row["kind"] == "refund")
    assert detail["payment_summary"] == {
        "status": "refunded", "mode": "simulated", "amount_minor": 222_000,
        "captured_minor": 222_000, "currency": "DOP", "occurred_at": refund_movement["created_at"],
        "pending_operation": None,
    }
    assert customer_payment["status"] == "refunded" and customer_payment["receipt_available"] is True
    assert {row["kind"] for row in customer_payment["movements"]} == {"authorization", "capture", "refund"}
    assert all(set(row) == {"kind", "amount_minor", "created_at"} for row in customer_payment["movements"])

    async def emulate_previous_payment(db):
        record = await db.get(Payment, UUID(checkout["id"]))
        record.method_brand = None
        record.method_last4 = None

    run(emulate_previous_payment)
    receipt = call(client, receipt_path, auth=customer, method="GET")
    assert receipt.status_code == 200
    receipt_text = PdfReader(BytesIO(receipt.content)).pages[0].extract_text()
    assert "Reembolsado" in receipt_text and "Importe reembolsado" in receipt_text
    assert "Tarjeta de prueba" in receipt_text and "Visa terminada en" not in receipt_text


@pytest.mark.parametrize("modality", ["home", "center"])
def test_directory_provider_receives_only_their_direct_scheduled_offer(dispatch_market, modality):
    client, run, actors, slot, reviewers = dispatch_market
    customer = actors["customer"]
    publish(client, actors, slot, modality)
    directory = f"/providers?market_id={slot['market_id']}&kind=independent"
    cards_path = f"/provider-directory?market_id={slot['market_id']}&kind=independent"
    image_data = BytesIO()
    Image.new("RGB", (512, 512), "gold").save(image_data, format="JPEG")
    portrait = b64encode(image_data.getvalue()).decode("ascii")

    async def set_details(db):
        provider = await db.scalar(select(Provider).where(Provider.display_name == "reviewer-0"))
        profile = await db.get(EvaluatorProfile, provider.evaluator_id)
        profile.personal_details = {"city": "Piántini", "bio": "Inspecciones de precompra", "photo": portrait,
                                    "full_name": "Nombre privado", "phone": "5555555555", "address": "Dirección privada"}
        other = await db.scalar(select(Provider).where(Provider.display_name == "reviewer-1"))
        other_profile = await db.get(EvaluatorProfile, other.evaluator_id)
        other_profile.personal_details = {"city": "reviewer-0"}
        hidden = await db.scalar(select(Provider).where(Provider.display_name == "reviewer-6"))
        hidden.active = False
        return str(hidden.id)

    hidden_id = run(set_details)
    page = expect(call(client, cards_path + "&limit=1", method="GET", auth=customer))
    assert page["next_cursor"] == page["items"][0]["id"]
    rest = expect(call(client, cards_path + f"&after={page['next_cursor']}", method="GET", auth=customer))
    assert len(rest["items"]) == 5 and rest["next_cursor"] is None
    assert hidden_id not in {item["id"] for item in page["items"] + rest["items"]}
    assert expect(call(client, cards_path + "&q=%25", method="GET", auth=customer)) == {"items": [], "next_cursor": None}
    [local] = expect(call(client, cards_path + "&q=piantini%20reviewer&modality=home", method="GET"))["items"]
    assert local["city"] == "Piántini" and local["modalities"] == ["home"]
    assert expect(call(client, cards_path + "&q=privada", method="GET"))["items"] == []
    assert expect(call(client, cards_path + "&min_rating=4", method="GET"))["items"] == []
    ranked = expect(call(client, cards_path + "&q=reviewer-0&limit=1", method="GET"))
    assert [item["id"] for item in ranked["items"]] == [local["id"]]
    tail = expect(call(client, cards_path + f"&q=reviewer-0&after={ranked['next_cursor']}", method="GET"))
    assert [item["display_name"] for item in tail["items"]] == ["reviewer-1"]
    first_match = expect(call(client, cards_path + "&q=reviewer&limit=1", method="GET"))
    ranked_rest = expect(call(client, cards_path + f"&q=reviewer&after={first_match['next_cursor']}", method="GET"))
    assert len(ranked_rest["items"]) == 5
    [first] = expect(call(client, directory + "&limit=1", method="GET", auth=customer))
    others = expect(call(client, directory + f"&after={first['id']}", method="GET", auth=customer))
    assert len(others) == 5 and first not in others
    assert expect(call(client, directory + "&q=%25", method="GET", auth=customer)) == []
    assert call(client, f"/providers/{hidden_id}/profile", method="GET", auth=customer).status_code == 404

    [provider] = expect(call(client, directory + "&q=REVIEWER-0", method="GET", auth=customer))
    path = f"/providers/{provider['id']}"
    profile = expect(call(client, path + "/profile", method="GET", auth=customer))
    assert profile["city"] == "Piántini" and profile["rating_count"] == 0
    assert all(key not in profile for key in ("full_name", "phone", "address", "evaluator_id"))
    rates = expect(call(client, path + "/rates", method="GET", auth=customer))
    assert {rate["modality"] for rate in rates} == {"home", "center"}
    card = expect(call(client, cards_path + "&q=REVIEWER-0", method="GET", auth=customer))["items"][0]
    assert card["id"] == provider["id"] and card["city"] == profile["city"]
    assert card["rating"] is None and card["rating_count"] == 0
    assert set(card["modalities"]) == {rate["modality"] for rate in rates}
    assert card["base_minor"] == min(rate["base_minor"] for rate in rates) and card["currency"] == "DOP"
    assert not {"full_name", "phone", "address", "evaluator_id", "bio"}.intersection(card)
    with Image.open(BytesIO(b64decode(card["photo"]))) as thumbnail:
        assert thumbnail.format == "JPEG" and thumbnail.size == (320, 320)
    [center] = expect(call(client, path + "/centers", method="GET", auth=customer))

    criteria = {**slot, "modality": modality, "timing": "scheduled", "channel": "direct",
                "location": LOCATION, "provider_id": provider["id"], "center_id": center["id"] if modality == "center" else None}
    starts = datetime.fromisoformat(slot["starts_at"])
    slot_query = {key: criteria[key] for key in ("market_id", "service_type_id", "vehicle_class_id", "modality", "location", "center_id")}
    slot_query["day"] = starts.date().isoformat()
    slots_path = path + "/checkout-slots"
    available = expect(call(client, slots_path, slot_query, auth=customer))
    assert set(available) == {"day", "first_day", "last_day", "starts_at"}
    assert starts in map(datetime.fromisoformat, available["starts_at"])
    assert (starts - timedelta(minutes=30)) in map(datetime.fromisoformat, available["starts_at"])
    assert expect(call(client, slots_path, {**slot_query, "day": "2000-01-01"}, auth=customer))["starts_at"] == []
    assert call(client, slots_path, slot_query, auth=reviewers["reviewer-0"]).status_code == 403
    assert call(client, f"/providers/{hidden_id}/checkout-slots", slot_query, auth=customer).status_code == 404
    quote = expect(call(client, "/checkout-quotes", criteria, auth=customer), 201)

    async def block_slot(db):
        evaluator = await db.scalar(select(Provider.evaluator_id).where(Provider.id == UUID(provider["id"])))
        block = CalendarBlock(evaluator_id=evaluator, starts_at=starts, ends_at=starts + timedelta(hours=1),
                              status="confirmed", source="manual")
        db.add(block)
        await db.flush()
        return block.id

    block_id = run(block_slot)
    remaining = expect(call(client, slots_path, slot_query, auth=customer))["starts_at"]
    assert starts not in map(datetime.fromisoformat, remaining)
    assert (starts + timedelta(hours=1)) in map(datetime.fromisoformat, remaining)
    conflict = confirm(client, quote["id"], customer)
    assert conflict.status_code == 409 and conflict.json()["code"] == "CHECKOUT_OFFER_UNAVAILABLE"
    assert call(client, f"/checkouts/{quote['id']}", method="GET", auth=customer).status_code == 404

    async def release_slot(db):
        block = await db.get_one(CalendarBlock, block_id)
        block.status = "cancelled"

    run(release_slot)
    checkout = expect(confirm(client, quote["id"], customer, meeting_address="Dirección de prueba"), 201)
    assert checkout["timing"] == "scheduled" and checkout["status"] == "searching"
    expected_address = "Dirección de prueba" if modality == "home" else None
    assert checkout["meeting_address"] == expected_address
    detail = expect(call(client, f"/me/activity-checkouts/{checkout['id']}", method="GET", auth=customer))
    assert detail["meeting_address"] == expected_address
    assert detail["provider_name"] == provider["display_name"]

    async def quote_snapshot(db):
        return (await db.get(CheckoutQuote, UUID(quote["id"]))).details

    assert "meeting_address" not in run(quote_snapshot)
    [appointment] = expect(call(client, "/me/scheduled-checkouts", method="GET", auth=customer))
    assert appointment["id"] == checkout["id"] and appointment["status"] == "pending"
    inbox = "/evaluator/scheduled-checkout-offers"
    assert expect(call(client, inbox, method="GET", auth=reviewers["reviewer-1"])) == []
    [offer] = expect(call(client, inbox, method="GET", auth=reviewers["reviewer-0"]))
    expect(call(client, f"/checkout-offers/{offer['id']}/accept", auth=reviewers["reviewer-0"]))
    updated = expect(call(client, f"/checkouts/{checkout['id']}", method="GET", auth=customer))
    assert updated["status"] == "assigned" and updated["booking_id"]

    notifications = "/evaluator/notifications"
    evaluator, other = reviewers["reviewer-0"], reviewers["reviewer-1"]
    feed = expect(call(client, notifications, method="GET", auth=evaluator))
    assert feed["appointment_count"] == 1
    [notice] = feed["appointments"]
    assert notice["id"] == updated["booking_id"] and datetime.fromisoformat(notice["starts_at"]) == starts
    assert expect(call(client, notifications, method="GET", auth=other))["appointments"] == []
    assert call(client, notifications, method="GET", auth=customer).status_code == 403

    account_key = "evaluator-approved"
    read_path = notifications + "/read"
    payload = {"keys": [account_key, f"booking-{notice['id']}"]}
    assert call(client, read_path, payload, method="PUT", auth=other).status_code == 204
    assert expect(call(client, notifications, method="GET", auth=evaluator))["appointment_count"] == 1
    for _ in range(2):
        assert call(client, read_path, payload, method="PUT", auth=evaluator).status_code == 204
    assert expect(call(client, notifications, method="GET", auth=evaluator)) == {
        "account_seen": [account_key], "appointments": [], "appointment_count": 0, "events": [], "event_count": 0,
    }
    booking_path = f"/bookings/{notice['id']}"
    messages = booking_path + "/messages"
    expect(call(client, messages, {"body": "Voy en camino."}, auth=evaluator), 201)
    assert expect(call(client, notifications, method="GET", auth=evaluator))["event_count"] == 0
    inbound = expect(call(client, messages, {"body": "Estoy en el punto acordado."}, auth=customer), 201)
    [event] = expect(call(client, notifications, method="GET", auth=evaluator))["events"]
    assert event["key"] == f"message-{inbound['id']}"
    assert event["booking_id"] == notice["id"] and event["open_chat"] is True
    assert event["preview"] == "Estoy en el punto acordado."
    assert expect(call(client, notifications, method="GET", auth=other))["event_count"] == 0
    assert call(client, messages + "/read", {"through_message_id": inbound["id"]}, auth=evaluator).status_code == 204
    assert expect(call(client, notifications, method="GET", auth=evaluator))["events"] == []

    preview = expect(call(client, booking_path + "/cancellation-preview", method="GET", auth=customer))
    expect(call(client, booking_path + "/cancel-live", {"accepted_fee_minor": preview["fee_minor"]}, auth=customer))
    [event] = expect(call(client, notifications, method="GET", auth=evaluator))["events"]
    assert event["key"] == f"cancelled-{notice['id']}" and event["open_chat"] is False
    assert call(client, read_path, {"keys": [event["key"]]}, method="PUT", auth=evaluator).status_code == 204
    assert expect(call(client, notifications, method="GET", auth=evaluator))["event_count"] == 0


def test_direct_now_and_proposal_conversion(dispatch_market):
    client, run, actors, slot, reviewers = dispatch_market
    customer = actors["customer"]
    publish(client, actors, slot, "center", cancellation_window_minutes=30)

    async def providers(db):
        whole_day = [{"weekday": day, "start_minute": 0, "end_minute": 1440} for day in range(7)]
        await db.execute(update(Availability).values(hours=whole_day))
        await db.execute(update(Center).values(hours=whole_day))
        await db.execute(update(Market).values(timezone=local_noon_timezone()))
        row = (await db.execute(select(Provider.id, Provider.display_name).where(
            Provider.display_name.in_(reviewers),
        ).order_by(Provider.display_name.desc()).limit(1))).one()
        return str(row.id), row.display_name
    provider_id, provider_label = run(providers)
    immediate = {**slot, "starts_at": None, "modality": "center", "timing": "now", "channel": "direct",
                 "location": LOCATION, "provider_id": provider_id}
    quote = expect(call(client, "/checkout-quotes", immediate, auth=customer), 201)
    booked = expect(confirm(client, quote["id"], customer), 201)
    assert quote["price"]["base_minor"] == 206_000 and quote["price"]["travel_minor"] == 0
    assert booked["payment"]["status"] == "authorized" and booked["status"] == "searching"
    availability = f"/checkouts/{quote['id']}/availability"
    assert expect(call(client, availability, method="GET", auth=customer)) == {
        "centers": [{"latitude": 18.48, "longitude": -69.92}], "evaluators": [],
    }
    assert call(client, availability, auth=actors["outsider"], method="GET").status_code == 404
    token = reviewers[provider_label]
    state = expect(call(client, "/evaluator/search/start", LOCATION, auth=token))
    [offer] = state["requests"]
    assert offer["selection"]["modality"] == "center" and not offer["approximate"]
    accepted = expect(call(client, f"/evaluator/requests/{offer['id']}/accept",
                           {"search_id": state["search_id"]}, auth=token))
    assert accepted["status"] == "assigned" and accepted["route"] is None
    cancel_path = f"/checkouts/{quote['id']}/cancel"
    protected = expect(call(client, cancel_path, {"pending_only": True}, auth=customer))
    assert protected["status"] == "assigned" and protected["payment"]["status"] == "authorized"
    cancelled = expect(call(client, cancel_path, auth=customer))
    assert cancelled["payment"]["captured_minor"] == (quote["price"]["total_minor"] + 5) // 10
    customer_payment_path = f"/me/activity-checkouts/{quote['id']}/payment"
    detail = expect(call(client, customer_payment_path, auth=customer, method="GET"))
    movements = {row["kind"]: row["amount_minor"] for row in detail["movements"]}
    assert movements["cancellation_fee"] == cancelled["payment"]["captured_minor"]
    assert movements["release"] + movements["cancellation_fee"] == movements["authorization"]
    receipt = call(client, customer_payment_path + "/receipt", auth=customer, method="GET")
    assert receipt.status_code == 200
    assert "Cargo por cancelación" in PdfReader(BytesIO(receipt.content)).pages[0].extract_text()

    request = expect(call(client, "/independent-requests", {**slot, "modality": "center"}, auth=customer,
                          extra={"Idempotency-Key": "managed-proposal-conversion"}), 201)
    worker, invite = next(iter(dispatch_tests.invitations(client, reviewers).items()))
    proposal_quote = dispatch_tests.preview(client, reviewers[worker], invite["id"])
    proposal = expect(call(client, f"/dispatch-invitations/{invite['id']}/proposals",
                           {"quote_id": proposal_quote["id"]}, auth=reviewers[worker]), 201)
    path = f"/independent-requests/{request['id']}/proposals/{proposal['id']}"
    assert call(client, path + "/select", auth=customer).json()["code"] == "USE_MANAGED_CHECKOUT"
    priced = expect(call(client, path + "/checkout-quote", auth=customer), 201)
    placed = expect(confirm(client, priced["id"], customer), 201)
    assert placed["request_id"] == request["id"] and placed["status"] == "assigned"
    expect(call(client, f"/independent-requests/{request['id']}/cancel", auth=customer))
    assert expect(call(client, f"/checkouts/{priced['id']}", auth=customer,
                       method="GET"))["payment"]["status"] == "released"


def test_automatic_company_chooses_only_qualified_technician(company_offer):
    client, run, ids, actors, company_id, local, _, _ = company_offer

    async def market_id(db):
        return str((await db.get(Provider, UUID(local["provider_id"]))).market_id)

    slot = {key: value for key, value in local.items() if key not in {"center_id", "provider_id"}}
    slot["market_id"] = run(market_id)
    publish(client, actors, slot, "center", required_capabilities=["scanner"],
            required_technician_capabilities=["certified"])
    data = {**slot, "channel": "automatic", "timing": "scheduled", "location": LOCATION}
    customer, owner, admin = (actors[role] for role in ("customer", "owner", "admin"))
    provider_path = f"/admin/providers/{local['provider_id']}/dispatch-profile"
    expect(call(client, provider_path, {"capabilities": ["scanner"]}, method="PUT", auth=admin))
    quote = expect(call(client, "/checkout-quotes", data, auth=customer), 201)
    assert quote["price_is_maximum"] and quote["location_options"] == []
    checkout = expect(confirm(client, quote["id"], customer), 201)
    assert checkout["status"] == "searching" and checkout["payment"]["status"] == "authorized"
    assert expect(call(client, "/me/checkout-offers", auth=owner, method="GET")) == []
    path = f"/admin/evaluators/{ids['team']}/checkout-capabilities"
    assert call(client, path, {"capabilities": ["certified"]}, method="PUT", auth=owner).status_code == 403
    expect(call(client, path, {"capabilities": ["certified"]}, method="PUT", auth=admin))

    async def wake(db):
        row = await db.get_one(Checkout, UUID(quote["id"]))
        row.next_action_at = now() - timedelta(seconds=1)

    run(wake)
    prepared = run(prepare_round)
    assert prepared is not None and len(prepared.candidates) == 1

    async def dispatch(db):
        assert await run_round(db, prepared)
        assert not await run_round(db, prepared)

    run(dispatch)
    [offer] = expect(call(client, "/me/checkout-offers", auth=owner, method="GET"))
    offer_path = f"/checkout-offers/{offer['id']}"
    [evaluator] = expect(call(client, offer_path + "/eligible-evaluators", auth=owner, method="GET"))
    assert evaluator["id"] == str(ids["team"])
    assert call(client, offer_path + "/accept", {"evaluator_id": str(ids["busy"])}, auth=owner).status_code == 409
    assert call(client, offer_path + "/accept", auth=owner).status_code == 422
    booking = expect(call(client, offer_path + "/accept", {"evaluator_id": evaluator["id"]}, auth=owner))
    assigned = expect(call(client, f"/checkouts/{quote['id']}", method="GET", auth=customer))
    assert assigned["location_options"][0]["center_id"] == local["center_id"]
    assert assigned["price"]["total_minor"] <= checkout["payment"]["amount_minor"]
    request_id = assigned["request_id"]
    assert expect(call(client, f"/bookings/{booking['booking_id']}", auth=actors["team"],
                       method="GET"))["company_id"] == company_id
    expect(call(client, f"/companies/{company_id}/inspection-requests/{request_id}/cancel", auth=owner))
    status = expect(call(client, f"/checkouts/{quote['id']}", auth=customer, method="GET"))
    assert status["status"] == "searching" and status["payment"]["status"] == "authorized"


@pytest.mark.parametrize("winner", ["company", "independent"])
def test_open_center_dispatch_assigns_at_the_authorized_winning_rate(company_offer, winner):
    client, run, ids, actors, company_id, local, _, _ = company_offer
    all_day = [{"weekday": day, "start_minute": 0, "end_minute": 1440} for day in range(7)]
    model_id = uuid4()
    photo_name = "b" * 64 + ".webp"
    photo_path = f"/vehicle-models/photos/models/{photo_name}"

    async def prepare(db):
        provider = await db.get(Provider, UUID(local["provider_id"]))
        await db.execute(update(Availability).values(hours=all_day))
        await db.execute(update(Center).values(hours=all_day))
        db.add(VehicleModel(id=model_id, make="Toyota", model="Corolla", category_code="sedan",
                            priority=0, search_text="toyota corolla", photo_key=f"vehicle-catalog/models/{photo_name}"))
        return str(provider.market_id)

    market = run(prepare)
    service, category = local["service_type_id"], local["vehicle_class_id"]
    customer, owner, independent = (actors[key] for key in ("customer", "owner", "independent"))
    shop = expect(call(client, "/me/provider", {"market_id": market, "display_name": "Independiente"},
                       method="PUT", auth=independent))
    prefix = f"/providers/{shop['id']}"
    center = expect(call(client, prefix + "/centers", {
        **catalog_tests.center_fields(service), **LOCATION, "hours": all_day,
    }, auth=independent), 201)
    expect(call(client, f"{prefix}/rates/{service}/{category}/center", {"base_minor": 190_000},
                method="PUT", auth=independent))
    expect(call(client, "/me/availability", {"hours": all_day}, method="PUT", auth=independent))
    expect(call(client, "/evaluator/search/start", LOCATION, auth=independent))
    data = {"market_id": market, "service_type_id": service, "vehicle_class_id": category,
            "location": LOCATION, "modality": "center", "timing": "now", "channel": "automatic",
            "vehicle_model_id": str(model_id), "vehicle_year": 2022}
    publish(client, actors, data, "center", round_seconds=120)

    quote = expect(call(client, "/checkout-quotes", data, auth=customer), 201)
    assert quote["location_options"] == [] and quote["price_is_maximum"]
    assert quote["price"]["total_minor"] == 222_000
    inbox_path = f"/me/checkout-offers?company_id={company_id}"
    assert expect(call(client, inbox_path, auth=owner, method="GET")) == []
    opened = expect(confirm(client, quote["id"], customer), 201)
    assert opened["status"] == "searching" and opened["location_options"] == []
    assert opened["booking_id"] is None and opened["payment"]["amount_minor"] == 222_000
    [pending_card] = expect(call(client, "/me/pending-checkouts", auth=customer, method="GET"))
    assert pending_card["vehicle_description"] == "Toyota Corolla 2022"
    assert pending_card["vehicle_photo_url"] == photo_path
    snapshot_path = "/customer/active-state"
    searching = expect(call(client, snapshot_path, auth=customer, method="GET"))["flow"]
    assert searching["vehicle_photo_url"] == photo_path
    assert expect(call(client, snapshot_path, auth=actors["outsider"], method="GET"))["flow"] is None
    activity_path = "/me/activity-checkouts"
    [activity] = expect(call(client, activity_path, auth=customer, method="GET"))
    assert (activity["id"], activity["status"], activity["timing"], activity["vehicle_photo_url"]) == (
        quote["id"], "searching", "now", photo_path,
    )
    assert expect(call(client, f"{activity_path}?before={quote['id']}", auth=customer, method="GET")) == []
    assert expect(call(client, activity_path, auth=actors["outsider"], method="GET")) == []
    radar = expect(call(client, f"/checkouts/{quote['id']}/availability", auth=customer, method="GET"))
    assert len(radar["centers"]) == 2 and radar["evaluators"] == []
    [company_offer_row] = expect(call(client, inbox_path, auth=owner, method="GET"))
    assert company_offer_row["service_name"] and "vehicle_description" in company_offer_row
    assert company_offer_row["seconds_left"] > 0
    assert expect(call(client, inbox_path, auth=actors["outsider"], method="GET")) == []
    search = expect(call(client, "/evaluator/search", method="GET", auth=independent))
    [self_offer] = search["requests"]
    assert self_offer["selection"]["modality"] == "center"
    if winner == "company":
        accept_path = f"/checkout-offers/{company_offer_row['id']}/accept"
        acceptance, assignee = {"evaluator_id": str(ids["team"])}, owner
        expected_center, total = local["center_id"], 222_000
    else:
        accept_path = f"/evaluator/requests/{self_offer['id']}/accept"
        acceptance, assignee = {"search_id": search["search_id"]}, independent
        expected_center, total = center["id"], 202_000

    path = f"/checkouts/{quote['id']}"
    if winner == "independent":
        async def change_authorization(db, amount):
            await db.execute(update(Payment).where(Payment.checkout_id == UUID(quote["id"])).values(amount_minor=amount))
        run(lambda db: change_authorization(db, total - 1))
        assert expect(call(client, accept_path, acceptance, auth=assignee), 409)["code"] == "PAYMENT_AUTHORIZATION_REQUIRED"
        searching = expect(call(client, path, auth=customer, method="GET"))
        assert searching["status"] == "searching" and searching["booking_id"] is None
        run(lambda db: change_authorization(db, opened["payment"]["amount_minor"]))

    chosen = expect(call(client, accept_path, acceptance, auth=assignee))
    assert chosen["status"] == "assigned"
    assigned = expect(call(client, path, auth=customer, method="GET"))
    assert assigned["status"] == "assigned" and assigned["booking_id"] == chosen["booking_id"]
    assert [option["center_id"] for option in assigned["location_options"]] == [expected_center]
    assert assigned["price"]["total_minor"] == total and not assigned["price_is_maximum"]
    assert assigned["route"] is None and assigned["payment"]["status"] == "authorized"
    snapshot = expect(call(client, snapshot_path, auth=customer, method="GET"))
    assert snapshot["flow"]["vehicle_photo_url"] == photo_path
    [reservation] = expect(call(client, "/me/active-reservations", auth=customer, method="GET"))
    assert reservation["vehicle_description"] == "Toyota Corolla 2022"
    assert reservation["vehicle_photo_url"] == photo_path
    [live_reservation] = snapshot["reservations"]
    assert (live_reservation["booking_id"], live_reservation["vehicle_photo_url"]) == (chosen["booking_id"], photo_path)
    journey = expect(call(client, f"/bookings/{chosen['booking_id']}/journey", auth=customer, method="GET"))
    assert journey["modality"] == "center" and journey["status"] == "assigned"
    assert journey["total_minor"] == total and journey["currency"] == assigned["price"]["currency"]
    [booking_card] = expect(call(client, "/bookings", auth=customer, method="GET"))
    assert booking_card["vehicle_description"] == "Toyota Corolla 2022"
    assert booking_card["vehicle_photo_url"] == photo_path
    assert booking_card["checkout_id"] == quote["id"]
    [assigned_activity] = expect(call(client, activity_path, auth=customer, method="GET"))
    assert (assigned_activity["status"], assigned_activity["booking_id"], assigned_activity["request_id"]) == (
        "assigned", chosen["booking_id"], assigned["request_id"],
    )
    detail = expect(call(client, f"{activity_path}/{quote['id']}", auth=customer, method="GET"))
    assert detail["center"] and detail["vehicle_photo_url"] == photo_path and detail["amount_minor"] == total
    owner_booking = expect(call(client, f"/bookings/{chosen['booking_id']}", auth=customer, method="GET"))
    assert owner_booking == booking_card
    evaluator = actors["team"] if winner == "company" else independent
    booking_path = f"/bookings/{chosen['booking_id']}"
    assert "vehicle_photo_url" not in expect(call(client, booking_path, auth=evaluator, method="GET"))
    evaluator_details = expect(call(client, booking_path + "?include_evaluator_details=true", auth=evaluator, method="GET"))
    assert evaluator_details["vehicle_photo_url"] == photo_path
    assert evaluator_details["evaluator_details"]["vehicle_description"] == booking_card["vehicle_description"]
    assert expect(call(client, "/bookings", auth=actors["outsider"], method="GET")) == []
    if winner == "company":
        [request_card] = expect(call(client, "/inspection-requests", auth=customer, method="GET"))
        assert request_card["vehicle_description"] == booking_card["vehicle_description"]
        assert request_card["vehicle_photo_url"] == photo_path
        assert request_card["checkout_id"] == quote["id"]

    async def capture(db):
        await payment.capture_request(db, UUID(assigned["request_id"]))
    run(capture)
    payment_path = f"/admin/simulated-payments/{quote['id']}"
    captured = expect(call(client, payment_path, method="GET", auth=actors["admin"]))
    assert captured["captured_minor"] == total
    entries = {entry["kind"]: entry["amount_minor"] for entry in captured["entries"]}
    assert entries["authorization"] == 222_000 and entries["capture"] == total
    assert entries.get("release", 0) == 222_000 - total


def test_guided_search_prefers_exact_then_center_then_wider_radius(dispatch_market):
    client, run, actors, slot, _ = dispatch_market
    customer = actors["customer"]
    publish(client, actors, slot, "home")
    publish(client, actors, slot, "center", radii_km=[2, 20, 40])
    data = {**slot, "modality": "home", "timing": "scheduled", "channel": "direct", "location": LOCATION}

    def browse():
        return expect(call(client, "/checkout-search", data, auth=customer))

    assert call(client, "/checkout-search", data, auth=actors["owner"]).status_code == 403
    assert browse()["stage"] == "exact"
    publish(client, actors, slot, "home", radii_km=[2, 20, 40])
    alternatives = browse()
    assert alternatives["stage"] == "nearby_center"
    assert len(alternatives["options"]) == 5
    choice = alternatives["options"][0]
    assert choice["center"] and choice["price"]["travel_minor"] == 0
    assert choice["quote_input"]["modality"] == "center"
    assert choice["quote_input"]["location"] == LOCATION

    async def existing_quotes(db):
        return (await db.scalars(select(CheckoutQuote.id))).all()

    assert run(existing_quotes) == []
    quote = expect(call(client, "/checkout-quotes", choice["quote_input"], auth=customer), 201)
    assert quote["location_options"][0]["center_id"] == choice["center_id"]

    automatic = expect(call(client, "/checkout-search", {**data, "channel": "automatic"}, auth=customer))
    assert automatic["stage"] == "nearby_center"
    automatic_choice = automatic["options"][0]
    assert automatic_choice["quote_input"]["provider_id"] is None
    quote = expect(call(client, "/checkout-quotes", automatic_choice["quote_input"], auth=customer), 201)
    assert [option["center_id"] for option in quote["location_options"]] == [automatic_choice["center_id"]]

    async def move_centers(db):
        await db.execute(update(Center).values(latitude=18.69))
    run(move_centers)
    wider = browse()
    assert wider["stage"] == "wider_radius"
    assert all(option["quote_input"]["location"] == LOCATION and option["quote_input"]["modality"] == "home"
               for option in wider["options"])

    async def move_home_base(db):
        await db.execute(update(HomeCoverage).values(latitude=20))
    run(move_home_base)
    assert browse()["stage"] == "wider_center"

    async def open_nearby_centers(db):
        hours = [{"weekday": day, "start_minute": 0, "end_minute": 1440} for day in range(7)]
        await db.execute(update(Availability).values(hours=hours))
        await db.execute(update(Center).values(hours=hours, latitude=18.48))
        await db.execute(update(Market).values(timezone=local_noon_timezone()))
    run(open_nearby_centers)
    data.pop("starts_at")
    data["timing"] = "now"
    immediate = browse()
    assert immediate["stage"] == "nearby_center"
    assert immediate["options"][0]["quote_input"]["timing"] == "now"


def test_guided_search_next_slot_respects_calendar_and_keeps_checkout_mode(dispatch_market):
    client, run, actors, slot, _ = dispatch_market
    customer = actors["customer"]
    publish(client, actors, slot, "center")
    original = datetime.fromisoformat(slot["starts_at"])
    opens = original + timedelta(hours=2)
    window = [{"weekday": (opens - timedelta(hours=4)).weekday(), "start_minute": 780, "end_minute": 960}]

    async def constrain_schedule(db):
        provider = await db.scalar(select(Provider).order_by(Provider.id).limit(1))
        await db.execute(update(Provider).where(Provider.id != provider.id).values(active=False))
        await db.execute(update(Availability).values(hours=window))
        await db.execute(update(Center).values(hours=window))
        db.add(CalendarBlock(evaluator_id=provider.evaluator_id, starts_at=opens,
                             ends_at=opens + timedelta(minutes=30), status="confirmed", source="manual"))
    run(constrain_schedule)

    data = {**slot, "modality": "center", "timing": "scheduled", "channel": "automatic", "location": LOCATION}
    alternatives = expect(call(client, "/checkout-search", data, auth=customer))
    assert alternatives["stage"] == "next_slot"
    [choice] = alternatives["options"]
    assert datetime.fromisoformat(choice["starts_at"]) == opens + timedelta(minutes=30)
    assert choice["quote_input"]["timing"] == "scheduled"
    assert choice["quote_input"]["channel"] == "automatic"
    assert choice["quote_input"]["provider_id"] is None
    assert choice["quote_input"]["center_id"] == choice["center_id"]
    quote = expect(call(client, "/checkout-quotes", choice["quote_input"], auth=customer), 201)
    assert datetime.fromisoformat(quote["starts_at"]) == opens + timedelta(minutes=30)
    assert [option["center_id"] for option in quote["location_options"]] == [choice["center_id"]]

    async def close_centers(db):
        await db.execute(update(Center).values(active=False))
    run(close_centers)
    assert expect(call(client, "/checkout-search", data, auth=customer)) == {"stage": "unavailable", "options": [], "map_areas": []}
