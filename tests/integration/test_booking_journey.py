import os
from urllib.parse import urlsplit
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import update

from app.core.config import get_settings
from app.integrations.maps.client import DrivingRoute
from app.modules.availability.models.availability import Availability
from app.modules.bookings.routers import journey as routes
from app.modules.bookings.services import journey
from app.modules.bookings.services import presence
from app.modules.centers.models.center import Center
from app.modules.checkout.models.checkout import CheckoutOffer
from app.modules.inspections.services import inspection, report
from app.modules.markets.models.market import Market
from app.roles.evaluator import service as evaluator_search
from app.roles.evaluator.schemas import DrivingRoute as EvaluatorRoute
from tests.integration import test_checkout as checkout
from tests.integration.test_authentication import call
from tests.integration.test_catalog_pricing import expect
from tests.integration.test_inspections import fake_storage, sample_photo, start_payload

pytestmark = checkout.pytestmark
runtime = checkout.runtime
marketplace = checkout.marketplace
dispatch_market = checkout.dispatch_market
live_home_market = checkout.live_home_market
simulator = checkout.simulator

ORIGIN = {"latitude": 18.4743, "longitude": -69.8845}
DESTINATION = {"latitude": 18.4773, "longitude": -69.8894}


def fix(point):
    return {**point, "accuracy_meters": 12}


def path_booking(booking):
    return f"/bookings/{booking}/journey"


@pytest.mark.parametrize("modality", ["home", "center"])
def test_request_accept_drive_arrive_and_complete(dispatch_market, monkeypatch, modality, fake_storage):
    client, run, actors, slot, reviewers = dispatch_market
    customer = actors["customer"]
    outsider = actors["outsider"]
    checkout.publish(client, actors, slot, modality)

    saved = expect(call(client, "/me/vehicles", {"vehicle_class_id": slot["vehicle_class_id"],
                        "name": "Toyota Corolla", "year": 2021, "plate": "A123456"}, auth=customer), 201)
    assert expect(call(client, "/me/vehicles", method="GET", auth=customer)) == [saved]
    assert expect(call(client, "/me/vehicles", method="GET", auth=outsider)) == []
    assert call(client, f"/me/vehicles/{saved['id']}", method="DELETE", auth=outsider).status_code == 404

    criteria = {
        **slot, "modality": modality, "timing": "scheduled",
        "channel": "automatic" if modality == "home" else "direct", "location": DESTINATION,
    }
    options = expect(call(client, "/checkout-search", criteria, auth=customer))["options"]
    quote = expect(call(client, "/checkout-quotes", {
        **options[0]["quote_input"], "vehicle_description": f"{saved['name']} {saved['year']}",
    }, auth=customer), 201)
    confirmed = expect(checkout.confirm(client, quote["id"], customer), 201)
    assert "A123456" not in str(confirmed)
    if modality == "home":
        assert confirmed["status"] == "searching"
        assert expect(call(client, "/me/pending-checkouts", method="GET", auth=customer)) == []
        offers = checkout.inbox(client, reviewers)
        winner = next(iter(offers))
        evaluator = reviewers[winner]
        booking = expect(call(client, f"/checkout-offers/{offers[winner]['id']}/accept", auth=evaluator))
        booking_id = booking["booking_id"]
    else:
        assert confirmed["status"] == "searching"
        evaluator = reviewers[options[0]["provider_name"]]
        [offer] = expect(call(client, "/evaluator/scheduled-checkout-offers", method="GET", auth=evaluator))
        proposed = expect(call(client, f"/checkout-offers/{offer['id']}/accept", auth=evaluator))
        assert proposed["status"] == "assigned"
        booking_id = proposed["booking_id"]
        assert expect(call(client, path_booking(booking_id), method="GET", auth=customer))["status"] == "assigned"
        assert expect(call(client, "/me/scheduled-checkouts", method="GET", auth=customer))[0]["status"] == "assigned"
    assert expect(call(client, f"/checkouts/{quote['id']}", method="GET", auth=customer))["booking_id"] == booking_id
    entrance = "Usa la entrada señalizada del estacionamiento"
    if modality == "center":
        async def set_entrance(db):
            await db.execute(update(Center).values(entrance_instructions=entrance))
        run(set_entrance)

    starts = datetime.fromisoformat(quote["starts_at"])
    current = starts - timedelta(minutes=15)
    monkeypatch.setattr(journey, "now", lambda: current)
    monkeypatch.setattr(routes, "now", lambda: current)
    endpoint = path_booking(booking_id)
    state = expect(call(client, endpoint, method="GET", auth=customer))
    assert state["status"] == "assigned"

    def activity_progress(stage, at):
        summary, = expect(call(client, "/me/activity-checkouts", method="GET", auth=customer))
        assert summary["booking_id"] == booking_id and summary["journey_status"] == stage
        assert datetime.fromisoformat(summary["journey_status_at"]) == datetime.fromisoformat(at)
        assert "position" not in summary and "location" not in summary

    activity_progress("assigned", next(step["at"] for step in state["timeline"] if step["key"] == "assigned"))
    assert expect(call(client, "/me/activity-checkouts", method="GET", auth=outsider)) == []

    def active_stage():
        snapshot = expect(call(client, "/customer/active-state", method="GET", auth=customer))
        reservation = next(row for row in snapshot["reservations"] if row["booking_id"] == booking_id)
        assert "latitude" not in reservation and "position" not in reservation
        assert reservation["modality"] == modality
        if reservation["journey_status"] == "arrived":
            assert datetime.fromisoformat(reservation["journey_status_at"]) == current
        return reservation["journey_status"]

    assert active_stage() == "assigned"
    assert state["destination"] and state["position"] is None
    assert call(client, endpoint, method="GET", auth=outsider).status_code == 404
    assert call(client, endpoint + "/location", fix(ORIGIN), method="PUT", auth=outsider).status_code == 404

    publisher = evaluator if modality == "home" else customer
    other = customer if modality == "home" else evaluator
    assert call(client, endpoint + "/location", fix(ORIGIN), method="PUT", auth=other).status_code == 404
    en_route = expect(call(client, endpoint + "/location", fix(ORIGIN), method="PUT", auth=publisher))
    assert en_route["status"] == "en_route"
    assert active_stage() == "en_route"
    activity_progress("en_route", current.isoformat())
    assert en_route["position"] == (ORIGIN if modality == "home" else None)
    if modality == "home":
        assert en_route["position_at"] is not None
        current += timedelta(seconds=46)
        stale = expect(call(client, endpoint, method="GET", auth=customer))
        assert stale["position"] is None and stale["position_at"] == en_route["position_at"]
        run(journey.purge_stale_positions)
        assert expect(call(client, endpoint, method="GET", auth=customer))["position_at"] == en_route["position_at"]
        assert call(client, endpoint + "/location", method="DELETE", auth=publisher).status_code == 204
        stopped = expect(call(client, endpoint, method="GET", auth=customer))
        assert stopped["position"] is None and stopped["position_at"] is None
        en_route = expect(call(client, endpoint + "/location", fix(ORIGIN), method="PUT", auth=publisher))
        assert en_route["position"] == ORIGIN

    real_provider = os.getenv("LIVE_TEST_OSRM_URL")
    if real_provider:
        monkeypatch.setenv("MAPS_OSRM_URL", real_provider)
        get_settings.cache_clear()
    else:
        async def controlled(origin, destination):
            return DrivingRoute(2500, 240, [origin, ((origin[0] + destination[0]) / 2, origin[1]), destination])
        monkeypatch.setattr(routes, "driving_route", controlled)

    body = {} if modality == "home" else {"origin": ORIGIN}
    assert call(client, endpoint + "/route", body, auth=outsider).status_code == 404
    path = expect(call(client, endpoint + "/route", body, auth=customer))
    assert path["duration_seconds"] > 0 and path["distance_meters"] > 0 and len(path["points"]) >= 3
    if modality == "center":
        assert call(client, endpoint + "/route", body, auth=evaluator).status_code == 404
        current = starts - timedelta(days=1)
        preview = expect(call(client, endpoint, method="GET", auth=customer))
        assert preview["can_route"] and not preview["can_share"]
        assert expect(call(client, endpoint + "/route", body, auth=customer)) == path
        current = starts - timedelta(minutes=15)
    assert expect(call(client, endpoint, method="GET", auth=evaluator))["status"] == "en_route"
    current += timedelta(seconds=7)
    middle = path["points"][len(path["points"]) // 2]
    movement = expect(call(client, endpoint + "/location", fix(middle), method="PUT", auth=publisher))
    assert movement["position"] == (middle if modality == "home" else None)
    current += timedelta(seconds=7)
    arrived = expect(call(client, endpoint + "/location", fix(state["destination"]), method="PUT", auth=publisher))
    assert arrived["status"] == "arrived"
    assert active_stage() == "arrived"
    activity_progress("arrived", current.isoformat())
    assert arrived["entrance_instructions"] == (entrance if modality == "center" else None)
    assert expect(call(client, endpoint, method="GET", auth=evaluator))["entrance_instructions"] is None
    if modality == "home":
        assert arrived["position"] is None and not arrived["can_share"]
        assert call(client, endpoint + "/location", fix(ORIGIN), method="PUT", auth=publisher).status_code == 409
        messages = f"/bookings/{booking_id}/messages"
        first = expect(call(client, messages, {"body": "Ya salgo"}, auth=customer), 201)
        assert first["read_at"] is None
        assert expect(call(client, messages, method="GET", auth=evaluator)) == [first]
        current += timedelta(seconds=1)
        second = expect(call(client, messages, {"body": "Te espero en la entrada"}, auth=evaluator), 201)
        assert expect(call(client, messages, method="GET", auth=customer)) == [first, second]
        assert call(client, messages, method="GET", auth=outsider).status_code == 404
        current += timedelta(seconds=1)
        newer = expect(call(client, messages, {"body": "Voy en camino"}, auth=customer), 201)
        read = messages + "/read"
        first_cursor = {"through_message_id": first["id"]}
        assert call(client, read, first_cursor, auth=outsider).status_code == 404
        assert call(client, read, first_cursor, auth=customer).status_code == 204
        assert expect(call(client, messages, method="GET", auth=customer)) == [first, second, newer]
        assert call(client, read, first_cursor, auth=evaluator).status_code == 204
        read_first = expect(call(client, messages, method="GET", auth=customer))[0]
        assert datetime.fromisoformat(read_first["read_at"]) == current
        current += timedelta(seconds=1)
        assert call(client, read, first_cursor, auth=evaluator).status_code == 204
        assert expect(call(client, messages, method="GET", auth=customer)) == [read_first, second, newer]
        assert call(client, read, {"through_message_id": second["id"]}, auth=customer).status_code == 204
        _, read_reply, unread_newer = expect(call(client, messages, method="GET", auth=evaluator))
        assert datetime.fromisoformat(read_reply["read_at"]) == current and unread_newer["read_at"] is None
    current += timedelta(seconds=50)
    assert expect(call(client, endpoint, method="GET", auth=customer))["position"] is None
    run(journey.purge_stale_positions)

    expect(call(client, f"/admin/service-types/{slot['service_type_id']}/inspection-templates",
                {"title": "Revisión básica", "fields": [
                    {"key": "motor", "label": "Motor", "kind": "check"},
                    *[{"key": key, "label": key.title(), "kind": "check", "required": False, "system": "engine"}
                      for key in ("aceite", "radiador", "soporte_motor", "catalizador")],
                    {"key": "luces", "label": "Luces", "kind": "check", "required": False},
                ]}, auth=actors["admin"]))
    monkeypatch.setattr(inspection, "now", lambda: current)
    scheduled = expect(call(client, endpoint, method="GET", auth=evaluator))
    assert scheduled["status"] == "arrived" and not scheduled["can_start_inspection"]
    blocked = call(client, f"/bookings/{booking_id}/inspection/start", auth=evaluator)
    assert blocked.status_code == 409 and blocked.json()["code"] == "INSPECTION_CANNOT_START"
    current = starts
    assert expect(call(client, endpoint, method="GET", auth=evaluator))["can_start_inspection"]
    work = expect(call(client, f"/bookings/{booking_id}/inspection/start", auth=evaluator), 201)
    started = expect(call(client, endpoint, method="GET", auth=customer))
    assert started["status"] == "in_progress" and started["inspection_progress"].items() >= {"recorded": 0, "total": 6}.items()
    activity_progress("in_progress", current.isoformat())
    draft_path = f"/inspections/{work['id']}"
    work = expect(call(client, draft_path, {
        "revision": work["revision"], "live_field": "motor",
        "answers": {"motor": {"value": "fail", "severity": "critical"},
                    "aceite": {"value": "pass"}, "radiador": {"value": "pass"}}, "notes": "Observación del borrador",
    }, method="PATCH", auth=evaluator))
    progress = expect(call(client, endpoint, method="GET", auth=customer))
    assert progress["inspection_progress"].items() >= {"recorded": 3, "total": 6}.items()
    group = next(g for g in progress["inspection_progress"]["systems"] if g["key"] == "engine")
    assert (group["recorded"], group["total"]) == (3, 5)
    assert progress["inspection_progress"]["active_system"] == "engine"
    assert progress["inspection_progress"]["revision"] == work["revision"]
    assert "Observación del borrador" not in str(progress) and "critical" not in str(progress)
    assert expect(call(client, endpoint, method="GET", auth=evaluator))["inspection_progress"] is None
    assert call(client, endpoint, method="GET", auth=outsider).status_code == 404
    work = expect(call(client, draft_path, {
        "revision": work["revision"], "answers": {"motor": None},
    }, method="PATCH", auth=evaluator))
    assert expect(call(client, endpoint, method="GET", auth=customer))["inspection_progress"]["recorded"] == 2
    photo = sample_photo()
    grant = expect(call(client, draft_path + "/evidence/upload-url", start_payload(photo, uuid4()), auth=evaluator))
    fake_storage[urlsplit(grant["upload_url"]).path.lstrip("/")] = photo
    photo_path = f"{draft_path}/evidence/{grant['evidence_id']}"
    expect(call(client, photo_path + "/confirm", auth=evaluator))
    assert call(client, photo_path + "/download", method="GET", auth=customer).status_code == 404
    work = expect(call(client, draft_path, {
        "revision": work["revision"], "answers": {
            "motor": {"value": "fail", "severity": "critical", "evidence_ids": [grant["evidence_id"]]},
            "luces": {"value": "not_applicable"}},
    }, method="PATCH", auth=evaluator))
    assert expect(call(client, endpoint, method="GET", auth=customer))["inspection_progress"]["recorded"] == 4
    submitted = expect(call(client, f"/inspections/{work['id']}/submit", {"revision": work["revision"]}, auth=evaluator))
    assert submitted["status"] == "submitted"
    assert submitted["answers"]["motor"]["severity"] == "critical"
    assert expect(call(client, photo_path + "/download", method="GET", auth=customer))["download_url"]
    payment = expect(call(client, f"/checkouts/{quote['id']}", method="GET", auth=customer))["payment"]
    assert payment["mode"] == "simulated" and payment["status"] == "captured"
    assert payment["captured_minor"] == payment["amount_minor"]
    final = expect(call(client, endpoint, method="GET", auth=customer))
    assert final["status"] == "completed" and final["destination"] is None and final["position"] is None
    assert final["inspection_progress"] is None
    monkeypatch.setattr(report, "now", lambda: current)
    assert run(report.render_pending_report)
    pdf = call(client, draft_path + "/report/file", auth=customer, method="GET")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF-")
    payment_path = f"/me/activity-checkouts/{quote['id']}/payment"
    detail = expect(call(client, payment_path, auth=customer, method="GET"))
    assert detail["receipt_available"] and detail["pending_operation"] is None
    assert call(client, payment_path + "/receipt", auth=customer, method="GET").content.startswith(b"%PDF-")
    if modality == "home":
        assert call(client, messages, {"body": "Gracias"}, auth=evaluator).json()["code"] == "BOOKING_CHAT_CLOSED"


def test_immediate_inspection_can_start_after_arrival_before_estimated_time(live_home_market, monkeypatch):
    client, _, actors, slot, reviewers = live_home_market
    customer = actors["customer"]
    evaluator = next(iter(reviewers.values()))

    async def route(origin, destination):
        return EvaluatorRoute(provider="mapbox", distance_meters=2_500, duration_seconds=240,
                              coordinates=[(origin.longitude, origin.latitude), (destination.longitude, destination.latitude)])

    monkeypatch.setattr(evaluator_search, "shortest_driving_route", route)
    expect(call(client, "/evaluator/search/start", checkout.LOCATION, auth=evaluator))
    checkout.open_home_checkout(client, slot, customer)
    search = expect(call(client, "/evaluator/search", method="GET", auth=evaluator))
    offer, = search["requests"]
    booking = expect(call(client, f"/evaluator/requests/{offer['id']}/accept", {"search_id": search["search_id"]}, auth=evaluator))
    assert booking["status"] == "assigned"
    booking_id = booking["booking_id"]
    start = f"/bookings/{booking_id}/inspection/start"
    endpoint = path_booking(booking_id)
    tracking = endpoint + "/location-session"
    assert call(client, start, auth=evaluator).status_code == 409
    assert call(client, tracking, auth=customer).status_code == 404
    assert call(client, tracking, fix(ORIGIN), method="PUT", auth=evaluator).status_code == 401
    scoped = expect(call(client, tracking, auth=evaluator))["token"]
    assert call(client, endpoint, method="GET", auth=scoped).status_code == 401
    assert call(client, path_booking(uuid4()) + "/location-session", fix(ORIGIN), method="PUT", auth=scoped).status_code == 401
    assert expect(call(client, tracking, fix(ORIGIN), method="PUT", auth=scoped)) == {"active": True}
    customer_journey = expect(call(client, endpoint, method="GET", auth=customer))
    assert customer_journey["status"] == "en_route" and customer_journey["position"] == ORIGIN
    state = expect(call(client, endpoint, method="GET", auth=evaluator))
    early = datetime.fromisoformat(state["starts_at"]) - timedelta(minutes=1)
    monkeypatch.setattr(routes, "now", lambda: early)
    monkeypatch.setattr(inspection, "now", lambda: early)
    assert not expect(call(client, endpoint, method="GET", auth=evaluator))["can_start_inspection"]
    assert call(client, start, auth=evaluator).status_code == 409
    far = call(client, endpoint + "/arrival", fix({**ORIGIN, "latitude": ORIGIN["latitude"] + .5}), auth=evaluator)
    assert far.status_code == 409 and far.json()["code"] == "ARRIVAL_TOO_FAR"
    arrived = expect(call(client, endpoint + "/arrival", auth=evaluator))
    assert arrived["status"] == "arrived" and arrived["can_start_inspection"]
    assert arrived["position"] is None and not arrived["can_share"]
    assert call(client, tracking, fix(ORIGIN), method="PUT", auth=scoped).status_code == 409
    assert call(client, tracking, auth=evaluator).status_code == 409
    assert not expect(call(client, endpoint, method="GET", auth=customer))["can_start_inspection"]
    expect(call(client, f"/admin/service-types/{slot['service_type_id']}/inspection-templates",
                {"title": "Revisión básica", "fields": [{"key": "motor", "label": "Motor", "kind": "check"}]}, auth=actors["admin"]))
    started = expect(call(client, start, auth=evaluator), 201)
    assert datetime.fromisoformat(started["started_at"]) == early
    assert expect(call(client, start, auth=evaluator))["id"] == started["id"]
    in_progress = expect(call(client, endpoint, method="GET", auth=evaluator))
    assert in_progress["status"] == "in_progress" and not in_progress["can_start_inspection"]
    assert call(client, "/auth/logout", auth=evaluator).status_code == 204
    assert call(client, tracking, fix(ORIGIN), method="PUT", auth=scoped).status_code == 401


def test_online_areas_are_rounded_revocable_and_expire(dispatch_market, monkeypatch):
    client, run, actors, slot, reviewers = dispatch_market
    customer = actors["customer"]
    evaluator = next(iter(reviewers.values()))
    checkout.publish(client, actors, slot, "home")
    async def setup(db):
        await db.execute(update(Market).values(timezone=checkout.local_noon_timezone()))
        await db.execute(update(Availability).values(hours=[
            {"weekday": day, "start_minute": 0, "end_minute": 1440} for day in range(7)
        ]))
    run(setup)
    criteria = {**slot, "starts_at": None, "modality": "home", "timing": "now", "location": ORIGIN}
    assert expect(call(client, "/checkout-availability", criteria, auth=customer)) == []
    assert call(client, "/me/evaluator-presence", fix(ORIGIN), method="PUT", auth=customer).status_code == 403
    assert call(client, "/me/evaluator-presence", fix(ORIGIN), method="PUT", auth=evaluator).status_code == 204
    regions = expect(call(client, "/checkout-availability", criteria, auth=customer))
    assert regions == [{"latitude": round(ORIGIN["latitude"], 2), "longitude": round(ORIGIN["longitude"], 2)}]
    assert call(client, "/me/evaluator-presence", method="DELETE", auth=evaluator).status_code == 204
    assert expect(call(client, "/checkout-availability", criteria, auth=customer)) == []

    state = expect(call(client, "/evaluator/search/start", ORIGIN, auth=evaluator))
    assert expect(call(client, "/checkout-availability", criteria, auth=customer)) == regions
    opened = checkout.open_home_checkout(client, slot, customer)
    radar_path = f"/checkouts/{opened['id']}/availability"
    assert expect(call(client, radar_path, method="GET", auth=customer)) == {
        "evaluators": regions, "centers": [],
        "search": {"radius_meters": 10_000, "expanded": False, "awaiting_response": True},
    }
    assert call(client, radar_path, method="GET", auth=actors["outsider"]).status_code == 404

    async def next_radius(db):
        await db.execute(update(CheckoutOffer).where(
            CheckoutOffer.checkout_id == UUID(opened["id"]), CheckoutOffer.status == "offered",
        ).values(radius_index=1))

    run(next_radius)
    assert expect(call(client, radar_path, method="GET", auth=customer))["search"] == {
        "radius_meters": 20_000, "expanded": True, "awaiting_response": True,
    }

    async def expire_offer(db):
        await db.execute(update(CheckoutOffer).where(
            CheckoutOffer.checkout_id == UUID(opened["id"]), CheckoutOffer.status == "offered",
        ).values(status="expired"))

    run(expire_offer)
    assert expect(call(client, radar_path, method="GET", auth=customer)) == {
        "evaluators": [], "centers": [],
        "search": {"radius_meters": 20_000, "expanded": True, "awaiting_response": False},
    }
    moved = {"latitude": 18.4863, "longitude": -69.8864}
    expect(call(client, "/evaluator/search/location", {**moved, "search_id": state["search_id"]},
                method="PUT", auth=evaluator))
    assert expect(call(client, "/checkout-availability", criteria, auth=customer)) == [
        {"latitude": round(moved["latitude"], 2), "longitude": round(moved["longitude"], 2)}
    ]
    expect(call(client, "/evaluator/search/stop", {"search_id": state["search_id"]}, auth=evaluator))
    assert expect(call(client, "/checkout-availability", criteria, auth=customer)) == []
    assert call(client, "/me/evaluator-presence", fix(ORIGIN), method="PUT", auth=evaluator).status_code == 204
    expired_at = presence.now() + timedelta(seconds=71)
    monkeypatch.setattr(presence, "now", lambda: expired_at)
    assert expect(call(client, "/checkout-availability", criteria, auth=customer)) == []
