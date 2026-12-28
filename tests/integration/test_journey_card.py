import json
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import func, select, update

from app.core.config import get_settings
from app.core.security import now
from app.integrations.maps.client import DrivingRoute
from app.modules.bookings.models.journey import BookingJourney
from app.roles.evaluator import service as evaluator_search
from app.modules.inspections.models.report import InspectionReport
from app.modules.notifications.models.push import PushDelivery
from app.modules.bookings.services import visit_details
from app.workers.push_tasks import deliver_one
from tests.integration import test_checkout as checkout
from tests.integration.test_authentication import call
from tests.integration.test_booking_journey import ORIGIN, EvaluatorRoute, fix, path_booking
from tests.integration.test_catalog_pricing import expect, marketplace, pytestmark, runtime
from tests.integration.test_checkout import live_home_market
from tests.integration.test_independent_dispatch import dispatch_market

CARD, PLAIN = "ExpoPushToken[card]", "ExpoPushToken[plain]"


@pytest.fixture
def trip(live_home_market, monkeypatch):
    client, run, actors, slot, reviewers = live_home_market
    monkeypatch.setenv("EXPO_PUSH_ENABLED", "true")
    get_settings.cache_clear()
    customer, evaluator = actors["customer"], next(iter(reviewers.values()))

    async def shortest(origin, destination):
        return EvaluatorRoute(provider="mapbox", distance_meters=2_500, duration_seconds=240,
                              coordinates=[(origin.longitude, origin.latitude), (destination.longitude, destination.latitude)])

    async def driving(origin, destination):
        return DrivingRoute(5_000, 661, [origin, destination])

    monkeypatch.setattr(evaluator_search, "shortest_driving_route", shortest)
    monkeypatch.setattr(visit_details, "driving_route", driving)
    expect(call(client, "/evaluator/search/start", checkout.LOCATION, auth=evaluator))
    checkout.open_home_checkout(client, slot, customer)
    search = expect(call(client, "/evaluator/search", method="GET", auth=evaluator))
    booking = expect(call(client, f"/evaluator/requests/{search['requests'][0]['id']}/accept",
                          {"search_id": search["search_id"]}, auth=evaluator))["booking_id"]
    # Registered after the assignment so only tracking events are observed.
    for token, card in ((CARD, True), (PLAIN, False)):
        assert call(client, f"/me/push-devices/{uuid4()}", {"token": token, "journey_card": card, "journey_vehicle": card},
                    method="PUT", auth=customer).status_code == 204

    def drain(*, due=True):
        sent = []

        def transport(request):
            sent.append(json.loads(request.content))
            return httpx.Response(200, json={"data": {"status": "ok", "id": "ticket"}})

        async def deliver(db):
            if due:
                await db.execute(update(PushDelivery).where(PushDelivery.ticket.is_(None), PushDelivery.next_attempt.is_not(None))
                                 .values(next_attempt=now() - timedelta(seconds=1)))
            async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as expo:
                while await deliver_one(db, expo):
                    await db.flush()

        run(deliver)
        return {token: [message for message in sent if message["to"] == token] for token in (CARD, PLAIN)}

    return client, run, actors, slot, evaluator, booking, drain


def test_card_follows_every_stage_and_replaces_single_notices(trip, monkeypatch):
    client, run, actors, slot, evaluator, booking, drain = trip
    location = path_booking(booking) + "/location"
    expect(call(client, location, fix(ORIGIN), method="PUT", auth=evaluator))
    sent = drain()
    [message], [] = sent[CARD], sent[PLAIN]
    assert not {"title", "body", "sound"} & message.keys() and message["priority"] == "high"
    data = message["data"]
    assert (data["kind"], data["target"], data["stage"], data["minutes"]) == ("journey", booking, "en_route", 12)
    assert data["stale_at"] - data["updated_at"] == 300 and data["vehicle"]
    assert set(data) <= {"kind", "target", "recipient", "stage", "name", "minutes", "updated_at", "stale_at", "vehicle", "model", "seq"}

    def move_window(db):
        return db.execute(update(BookingJourney).values(received_at=now() - timedelta(seconds=130)))

    run(move_window)
    expect(call(client, location, fix(ORIGIN), method="PUT", auth=evaluator))
    [update_message] = drain()[CARD]
    assert update_message["data"]["seq"] > data["seq"]

    # A due update without a recent position is dropped: the phone already expires the estimate.
    run(move_window)
    expect(call(client, location, fix(ORIGIN), method="PUT", auth=evaluator))
    run(move_window)
    assert drain()[CARD] == []

    expect(call(client, path_booking(booking) + "/arrival", auth=evaluator))
    sent = drain()
    assert [m["data"]["stage"] for m in sent[CARD]] == ["arrived"]
    assert [m["data"]["kind"] for m in sent[PLAIN]] == ["arrival"]

    fields = [{"key": key, "label": key, "kind": "check", "required": key != "luces"} for key in ("motor", "frenos", "luces")]
    expect(call(client, f"/admin/service-types/{slot['service_type_id']}/inspection-templates",
                {"title": "Revisión", "fields": fields}, auth=actors["admin"]))
    draft = expect(call(client, f"/bookings/{booking}/inspection/start", auth=evaluator), 201)
    [started] = drain()[CARD]
    assert (started["data"]["stage"], started["data"]["recorded"], started["data"]["total"]) == ("in_progress", 0, 3)
    for key in ("motor", "frenos"):
        draft = expect(call(client, f"/inspections/{draft['id']}", {"revision": draft["revision"], "answers": {key: {"value": "pass"}}},
                            method="PATCH", auth=evaluator))
    sent = drain()[CARD]
    assert 1 <= len(sent) <= 2 and sent[-1]["data"]["recorded"] == 2

    draft = expect(call(client, f"/inspections/{draft['id']}/submit", {"revision": draft["revision"]}, auth=evaluator))

    async def request_card(db, moment):
        from app.modules.notifications.services.push import journey_push
        customer = await db.scalar(select(PushDelivery.user_id).limit(1))
        await journey_push(db, customer, UUID(booking), moment)

    run(lambda db: request_card(db, "progress:late"))
    assert drain()[CARD] == []
    run(lambda db: db.execute(update(InspectionReport).values(
        status="ready", size_bytes=1, sha256="0" * 64, ready_at=now())))
    run(lambda db: request_card(db, "report"))
    [report] = drain()[CARD]
    assert report["data"]["stage"] == "report"


def test_card_closes_with_the_booking_and_respects_the_device(trip, monkeypatch):
    client, run, actors, slot, evaluator, booking, drain = trip

    async def offline(origin, destination):
        raise HTTPException(503)

    monkeypatch.setattr(visit_details, "driving_route", offline)
    expect(call(client, path_booking(booking) + "/location", fix(ORIGIN), method="PUT", auth=evaluator))
    [message] = drain()[CARD]
    assert message["data"]["stage"] == "en_route" and "minutes" not in message["data"]

    expect(call(client, f"/bookings/{booking}/cancel-live", {"reason": "Cambio de planes"}, auth=actors["customer"]))
    [closed] = drain()[CARD]
    assert set(closed["data"]) == {"kind", "target", "recipient", "stage", "seq"} and closed["data"]["stage"] == "closed"


def test_card_is_not_queued_when_push_is_only_for_evaluators(trip, monkeypatch):
    client, run, _, _, evaluator, booking, _ = trip
    monkeypatch.setenv("EXPO_PUSH_EVALUATOR_ONLY", "true")
    get_settings.cache_clear()
    expect(call(client, path_booking(booking) + "/location", fix(ORIGIN), method="PUT", auth=evaluator))
    assert run(lambda db: db.scalar(select(func.count()).select_from(PushDelivery))) == 0


def test_short_name_and_vehicle_never_expose_the_vin():
    assert [visit_details.short_name(name) for name in ("Omar Méndez Tejada", "Omar", "")] == ["Omar M.", "Omar", ""]
    assert visit_details.VIN.search("Toyota 1HGCM82633A004352") and not visit_details.VIN.search("Hyundai Tucson 2021")
