from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from app.core.security import now
from app.integrations.maps import client as maps
from app.modules.bookings.services import scheduled
from app.modules.bookings.services.journey import Journey
from tests.integration import test_catalog_pricing as catalog
from tests.integration.test_authentication import call
from tests.integration.test_catalog_pricing import HOURS, expect

pytestmark = catalog.pytestmark
runtime = catalog.runtime
marketplace = catalog.marketplace


def test_scheduled_publication_acceptance_reschedule_and_cancellation(marketplace, monkeypatch):
    client, _, _, actors, market, service, sedan, _, starts = marketplace
    customer, evaluator, outsider = (actors[name] for name in ("customer", "independent", "outsider"))
    provider = expect(call(client, "/me/provider", {"market_id": market, "display_name": "Independiente"},
                           auth=evaluator, method="PUT"))
    provider_path = f"/providers/{provider['id']}"
    location = {"latitude": 18.48, "longitude": -69.92}
    expect(call(client, provider_path + "/coverage", {**location, "max_drive_meters": 15_000},
                auth=evaluator, method="PUT"))
    expect(call(client, provider_path + f"/rates/{service}/{sedan}/home", {"base_minor": 200_000},
                auth=evaluator, method="PUT"))
    expect(call(client, "/me/availability", {"hours": HOURS}, auth=evaluator, method="PUT"))

    async def driving_distance(*_):
        return 1_000

    monkeypatch.setattr(maps, "driving_distance", driving_distance)
    own, offered = "/me/scheduled-requests", "/evaluator/scheduled-requests"
    request_id = str(uuid4())
    payload = {"id": request_id, "market_id": market, "service_type_id": service,
               "vehicle_class_id": sedan, "vehicle_description": "Sedán 2020", "location": location,
               "starts_at": starts.isoformat()}
    too_soon = call(client, own, {**payload, "starts_at": (now() + timedelta(hours=3)).isoformat()}, auth=customer)
    assert expect(too_soon, 422)["code"] == "SCHEDULE_LEAD_REQUIRED"
    created = expect(call(client, own, payload, auth=customer), 201)
    assert created["status"] == "published"
    assert expect(call(client, own, payload, auth=customer), 201)["id"] == request_id
    [visible] = expect(call(client, offered, auth=evaluator, method="GET"))
    assert visible["id"] == request_id and visible["location"] == location
    assert visible["customer_name"] == "customer" and visible["estimated_price"] and visible["total_minor"] == 200_000
    assert expect(call(client, own, auth=outsider, method="GET")) == []
    assert call(client, f"{own}/{request_id}", {"location": location, "starts_at": starts.isoformat()},
                auth=outsider, method="PATCH").status_code == 404

    proposed = expect(call(client, f"{offered}/{request_id}/accept", auth=evaluator))
    assert proposed["status"] == "awaiting_customer" and proposed["booking_id"] is None
    assert expect(call(client, offered + "?assigned=true", auth=evaluator, method="GET")) == []
    assert expect(call(client, offered + "?pending=true", auth=evaluator, method="GET")) == [proposed]
    assert expect(call(client, f"{offered}/{request_id}/accept", auth=evaluator)) == proposed
    confirmation = f"{own}/{request_id}/confirm-evaluator"
    decline = f"{own}/{request_id}/decline-evaluator"
    assert call(client, confirmation, {"proposal_id": proposed["proposal_id"]}, auth=outsider).status_code == 404
    assert expect(call(client, decline, {"proposal_id": proposed["proposal_id"]}, auth=customer))["status"] == "published"
    second_proposal = expect(call(client, f"{offered}/{request_id}/accept", auth=evaluator))
    withdrawn = expect(call(client, f"{offered}/{request_id}/withdraw",
                            {"proposal_id": second_proposal["proposal_id"]}, auth=evaluator))
    assert withdrawn["status"] == "published"
    third_proposal = expect(call(client, f"{offered}/{request_id}/accept", auth=evaluator))
    assert call(client, confirmation, {"proposal_id": proposed["proposal_id"]}, auth=customer).status_code == 409
    taken = expect(call(client, confirmation, {"proposal_id": third_proposal["proposal_id"]}, auth=customer))
    assert taken["status"] == "accepted" and taken["location"] == location
    assert taken["booking_id"] and taken["total_minor"] == third_proposal["total_minor"]
    assert expect(call(client, confirmation, {"proposal_id": third_proposal["proposal_id"]}, auth=customer)) == taken
    assert call(client, f"{offered}/{request_id}/withdraw",
                {"proposal_id": third_proposal["proposal_id"]}, auth=evaluator).status_code == 409
    [assigned] = expect(call(client, offered + "?assigned=true", auth=evaluator, method="GET"))
    assert assigned["booking_id"] == taken["booking_id"] and assigned["status"] == "accepted"
    assert expect(call(client, offered, auth=evaluator, method="GET")) == []
    early = call(client, f"/bookings/{taken['booking_id']}/journey/arrival", auth=evaluator)
    assert expect(early, 409)["code"] == "JOURNEY_NOT_ACTIVE"

    later = {"location": location, "starts_at": (starts + timedelta(hours=2)).isoformat()}
    with monkeypatch.context() as frozen:
        frozen.setattr(scheduled, "now", lambda: starts - timedelta(minutes=59))
        edit = call(client, f"{own}/{request_id}", later, auth=customer, method="PATCH")
        assert expect(edit, 409)["code"] == "SCHEDULE_EDIT_WINDOW_CLOSED"
    changed = expect(call(client, f"{own}/{request_id}", later, auth=customer, method="PATCH"))
    assert changed["status"] == "published" and changed["booking_id"] is None
    old = expect(call(client, f"/bookings/{taken['booking_id']}", auth=customer, method="GET"))
    assert old["status"] == "cancelled"

    retaken_proposal = expect(call(client, f"{offered}/{request_id}/accept", auth=evaluator))
    retaken = expect(call(client, confirmation, {"proposal_id": retaken_proposal["proposal_id"]}, auth=customer))
    assert retaken["booking_id"] != taken["booking_id"]
    assert expect(call(client, f"{offered}/{request_id}/cancel", auth=evaluator))["status"] == "cancelled"
    assert expect(call(client, f"{own}/{request_id}", auth=customer, method="GET"))["status"] == "cancelled"
    history = expect(call(client, "/me/assigned-bookings?history=true", auth=evaluator, method="GET"))
    assert {row["id"] for row in history} >= {taken["booking_id"], retaken["booking_id"]}

    second = str(uuid4())
    expect(call(client, own, {**payload, "id": second}, auth=customer), 201)
    expect(call(client, f"{offered}/{second}/accept", auth=evaluator))
    assert expect(call(client, f"{own}/{second}/cancel", auth=customer))["status"] == "cancelled"

    latest = "?limit=1&starts_at_desc=true"
    [newer] = expect(call(client, own + latest, auth=customer, method="GET"))
    assert newer["id"] == request_id
    [older] = expect(call(client, f"{own}{latest}&after={newer['id']}", auth=customer, method="GET"))
    assert older["id"] == second
    [new_booking] = expect(call(client, "/bookings" + latest, auth=customer, method="GET"))
    [old_booking] = expect(call(client, f"/bookings{latest}&before={new_booking['id']}", auth=customer, method="GET"))
    assert new_booking["id"] == retaken["booking_id"] and old_booking["id"] == taken["booking_id"]

    modified = "?limit=1&updated_at_desc=true"
    [recent] = expect(call(client, own + modified, auth=customer, method="GET"))
    assert recent["id"] == second
    [prior] = expect(call(client, f"{own}{modified}&after={recent['id']}", auth=customer, method="GET"))
    assert prior["id"] == request_id and recent["updated_at"] > prior["updated_at"]
    [recent_booking] = expect(call(client, "/bookings" + modified, auth=customer, method="GET"))
    [prior_booking] = expect(call(client, f"/bookings{modified}&before={recent_booking['id']}",
                                 auth=customer, method="GET"))
    assert recent_booking["updated_at"] >= prior_booking["updated_at"]


def test_scheduled_journey_never_starts_the_previous_market_day(marketplace):
    starts = datetime(2027, 1, 5, 4, 30, tzinfo=UTC)
    quote = SimpleNamespace(starts_at=starts, ends_at=starts + timedelta(hours=1))
    record = SimpleNamespace(quote=quote, request=SimpleNamespace(status="confirmed"),
                             block=SimpleNamespace(status="confirmed"), rate=SimpleNamespace(modality="home"))
    journey = Journey(record, None, None, True, False, scheduled_timezone="America/Santo_Domingo")
    assert not journey.sharing_open(starts - timedelta(minutes=31))
    assert journey.sharing_open(starts - timedelta(minutes=30))


def test_evaluator_can_ignore_saved_hours_and_coverage_without_allowing_overlap(marketplace, monkeypatch):
    client, _, _, actors, market, service, sedan, _, starts = marketplace
    customer, evaluator, another_customer = (actors[key] for key in ("customer", "independent", "outsider"))
    config = {"market_id": market, "display_name": "Independiente"}
    provider = expect(call(client, "/me/provider", config, auth=evaluator, method="PUT"))
    assert provider["accept_any_request"] is False
    provider_path = f"/providers/{provider['id']}"
    coverage = {"latitude": 18.48, "longitude": -69.92, "max_drive_meters": 1_000}
    hours = [{"weekday": day, "start_minute": 60, "end_minute": 120} for day in range(7)]
    expect(call(client, provider_path + "/coverage", coverage, auth=evaluator, method="PUT"))
    expect(call(client, "/me/availability", {"hours": hours}, auth=evaluator, method="PUT"))
    expect(call(client, provider_path + f"/rates/{service}/{sedan}/home", {"base_minor": 200_000},
                auth=evaluator, method="PUT"))

    async def driving_distance(*_):
        return 50_000

    monkeypatch.setattr(maps, "driving_distance", driving_distance)
    own, offered = "/me/scheduled-requests", "/evaluator/scheduled-requests"
    payload = {"market_id": market, "service_type_id": service, "vehicle_class_id": sedan,
               "vehicle_description": "Sedán 2020", "starts_at": starts.isoformat(),
               "location": {"latitude": 18.82, "longitude": -70.10}}
    first = expect(call(client, own, {**payload, "id": str(uuid4())}, auth=customer), 201)
    overlapping = expect(call(client, own, {**payload, "id": str(uuid4())}, auth=another_customer), 201)
    accept = lambda row: call(client, f"{offered}/{row['id']}/accept", auth=evaluator)
    assert expect(accept(first), 409)["code"] == "EVALUATOR_UNAVAILABLE"

    assert expect(call(client, "/me/provider", {**config, "accept_any_request": True},
                       auth=evaluator, method="PUT"))["accept_any_request"] is True
    assert expect(call(client, "/me/provider", config, auth=evaluator, method="PUT"))["accept_any_request"] is True
    proposed = expect(accept(first))
    assert proposed["status"] == "awaiting_customer"
    assert expect(call(client, f"{own}/{first['id']}/confirm-evaluator",
                       {"proposal_id": proposed["proposal_id"]}, auth=customer))["status"] == "accepted"
    assert expect(accept(overlapping), 409)["code"] == "EVALUATOR_UNAVAILABLE"

    expect(call(client, f"{own}/{first['id']}/cancel", auth=customer))
    assert expect(call(client, "/me/provider", {**config, "accept_any_request": False},
                       auth=evaluator, method="PUT"))["accept_any_request"] is False
    assert expect(call(client, "/me/provider", auth=evaluator, method="GET"))["accept_any_request"] is False
    assert expect(call(client, provider_path + "/coverage", auth=evaluator, method="GET"))["max_drive_meters"] == 1_000
    assert expect(call(client, "/me/availability", auth=evaluator, method="GET"))["hours"] == hours
    assert expect(accept(overlapping), 409)["code"] == "EVALUATOR_UNAVAILABLE"


def test_evaluator_profile_persists_and_is_private(marketplace):
    client, _, _, actors, market, *_ = marketplace
    path = "/evaluator/profile"
    evaluator = actors["independent"]
    workspace = path + "/workspace"
    defaults = {"shortcuts": ["agenda", "earnings", "inspections"]}
    assert expect(call(client, workspace, auth=evaluator, method="GET")) == defaults
    for invalid in (["agenda", "agenda"], ["customer"]):
        assert call(client, workspace, {"shortcuts": invalid}, auth=evaluator, method="PUT").status_code == 422
    pins = {"shortcuts": ["notifications", "agenda", "settings"]}
    assert expect(call(client, workspace, pins, auth=evaluator, method="PUT")) == pins
    assert expect(call(client, path, auth=evaluator, method="GET")) == {"details": None}
    profile = {"full_name": "Evaluador de prueba", "phone": "8090000000", "city": "Santo Domingo", "bio": "Precompra",
               "address": "Dirección particular", "experience_years": 7, "service_languages": ["es", "en"]}
    saved = expect(call(client, path, profile, auth=evaluator, method="PUT"))
    assert expect(call(client, path, auth=evaluator, method="GET")) == {"details": saved}
    assert expect(call(client, workspace, auth=evaluator, method="GET")) == pins
    assert expect(call(client, workspace, auth=actors["other"], method="GET")) == defaults
    assert call(client, workspace, pins, auth=actors["customer"], method="PUT").status_code == 403
    assert expect(call(client, workspace, {"shortcuts": []}, auth=evaluator, method="PUT")) == {"shortcuts": []}
    assert expect(call(client, workspace, auth=evaluator, method="GET")) == {"shortcuts": []}
    assert expect(call(client, path, auth=evaluator, method="GET")) == {"details": saved}
    assert expect(call(client, path, auth=actors["other"], method="GET")) == {"details": None}
    assert call(client, path, auth=actors["customer"], method="GET").status_code == 403
    provider = expect(call(client, "/me/provider", {"market_id": market, "display_name": "Evaluador de prueba"},
                           auth=evaluator, method="PUT"))
    public_path = f"/providers/{provider['id']}/profile"
    public = expect(call(client, public_path, method="GET"))
    assert public["experience_years"] == 7 and public["service_languages"] == ["es", "en"]
    assert {"phone", "address", "email"}.isdisjoint(public)
    legacy = {key: value for key, value in profile.items() if key not in ("service_languages", "experience_years")}
    expect(call(client, path, legacy, auth=evaluator, method="PUT"))
    assert expect(call(client, public_path, method="GET"))["service_languages"] == ["es", "en"]
