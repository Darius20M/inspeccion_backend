import json
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import delete, select, update

from app.core.config import get_settings
from app.core.security import now
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.visit import BookingJourneyShare
from app.modules.bookings.services import visit, visit_details
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.checkout.models.checkout import CheckoutQuote
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.inspections.models.report import InspectionReport
from app.modules.notifications.models.push import PushDelivery
from app.modules.pricing.models.rate import Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.workers.push_tasks import deliver_one
from tests.integration import test_checkout as checkout
from tests.integration.test_authentication import call
from tests.integration.test_booking_journey import ORIGIN, fix, path_booking
from tests.integration.test_catalog_pricing import expect, marketplace, pytestmark, runtime
from tests.integration.test_checkout import live_home_market
from tests.integration.test_independent_dispatch import dispatch_market
from tests.integration.test_journey_card import trip

PIXEL = ("/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0"
         "Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q==")


def register(client, auth, token, **options):
    assert call(client, f"/me/push-devices/{uuid4()}", {"token": token, "card_version": 2, **options},
                method="PUT", auth=auth).status_code == 204


def deliver(run):
    sent = []

    def transport(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"data": {"status": "ok", "id": "ticket"}})

    async def drain(db):
        await db.execute(update(PushDelivery).where(PushDelivery.ticket.is_(None), PushDelivery.next_attempt.is_not(None))
                         .values(next_attempt=now() - timedelta(seconds=1)))
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as expo:
            while await deliver_one(db, expo):
                await db.flush()

    run(drain)
    return sent


def test_shared_tracking_hides_the_private_data_and_can_be_withdrawn(trip):
    client, run, actors, _, evaluator, booking, _ = trip
    customer, shares = actors["customer"], path_booking(booking) + "/shares"
    visit._estimates.clear()

    async def photo(db):
        profile = await db.scalar(select(EvaluatorProfile).join(CalendarBlock, CalendarBlock.evaluator_id == EvaluatorProfile.user_id)
                                  .join(Booking, Booking.calendar_block_id == CalendarBlock.id).where(Booking.id == UUID(booking)))
        profile.personal_details = {**(profile.personal_details or {}), "photo": PIXEL}

    run(photo)
    for stranger in (evaluator, actors["outsider"]):
        assert call(client, shares, {"audience": "seller"}, auth=stranger).status_code == 404
    seller = expect(call(client, shares, {"audience": "seller"}, auth=customer))
    assert expect(call(client, shares, {"audience": "seller"}, auth=customer)) == seller
    family = expect(call(client, shares, {"audience": "family"}, auth=customer))
    assert family["token"] != seller["token"]
    assert call(client, shares, {"audience": "press"}, auth=customer).status_code == 422
    assert seller["token"] not in str(run(lambda db: db.scalar(select(BookingJourneyShare.token_hash))))

    expect(call(client, path_booking(booking) + "/location", fix(ORIGIN), method="PUT", auth=evaluator))
    page = f"/journey-shares/{seller['token']}"
    view = expect(call(client, page + "?opened=true", method="GET"))
    assert (view["status"], view["minutes"], view["audience"]) == ("en_route", 12, "seller")
    assert set(view) == {"status", "audience", "starts_at", "timezone", "minutes", "updated_at", "recorded", "total",
                         "evaluator", "vehicle", "reviewed"}
    text = json.dumps(view)
    assert not any(word in text for word in ("latitude", "address", "minor", "booking", booking))
    expect(call(client, page, method="GET"))
    [listed, _] = expect(call(client, shares, method="GET", auth=customer))
    assert listed["view_count"] == 1 and listed["last_viewed_at"] and listed["token"] == seller["token"]

    # The signed photo opens without the app key, and only with its own signature.
    path = view["evaluator"]["photo_url"]
    image = client.get("/api/v1" + path)
    assert image.status_code == 200 and image.headers["content-type"] == "image/jpeg"
    assert client.get("/api/v1" + path[:-1] + ("0" if path[-1] != "0" else "1")).status_code == 404
    state = expect(call(client, path_booking(booking), method="GET", auth=customer))
    assert state["evaluator_photo_url"] == path and state["evaluator_rating"] is None

    assert call(client, f"{shares}/{seller['id']}", method="DELETE", auth=actors["outsider"]).status_code == 404
    assert call(client, f"{shares}/{seller['id']}", method="DELETE", auth=customer).status_code == 204
    assert call(client, page, method="GET").json()["code"] == "JOURNEY_SHARE_REVOKED"
    assert call(client, "/journey-shares/" + "a" * 32, method="GET").status_code == 404
    renewed = expect(call(client, shares, {"audience": "seller"}, auth=customer))
    assert renewed["token"] != seller["token"]

    expect(call(client, f"/bookings/{booking}/cancel-live", {"reason": "Cambio"}, auth=customer))
    assert call(client, f"/journey-shares/{renewed['token']}", method="GET").json()["code"] == "JOURNEY_SHARE_ENDED"
    assert call(client, shares, {"audience": "seller"}, auth=customer).status_code == 409
    assert expect(call(client, shares, method="GET", auth=customer)) == []


def test_customer_prepares_the_visit_and_the_evaluator_hears_it_once(trip):
    client, run, actors, _, evaluator, booking, _ = trip
    customer, path = actors["customer"], f"/bookings/{booking}/preparation"
    register(client, evaluator, "ExpoPushToken[evaluator]")
    register(client, customer, "ExpoPushToken[customer]", journey_card=True, journey_vehicle=True)
    empty = expect(call(client, path, method="GET", auth=customer))
    assert empty["editable"] and not empty["keys"] and empty["ready_at"] is None
    assert call(client, path, method="GET", auth=evaluator).status_code == 404
    items = {"keys": True, "registration": True, "space": False, "receiver": False}

    async def schedule(db):
        starts = now() + timedelta(minutes=50)
        await db.execute(update(Booking).values(confirmed_at=now() - timedelta(hours=5)))
        await db.execute(update(InspectionRequest).values(scheduled_publication=True))
        await db.execute(update(CheckoutQuote).values(timing="scheduled", starts_at=starts))
        await db.execute(update(Quote).where(Quote.id.in_(select(InspectionRequest.quote_id))).values(
            starts_at=starts, ends_at=starts + timedelta(hours=1)))
        await db.execute(delete(PushDelivery))

    run(schedule)

    def remind():
        visit._next_scan = None
        run(visit.send_visit_reminders)
        return deliver(run)

    sent = remind()
    cards = [m for m in sent if m["to"] == "ExpoPushToken[customer]"]
    assert [m["data"]["stage"] for m in cards] == ["upcoming"] and "title" not in cards[0]
    # The other phones of the customer (without the new card) receive the ordinary reminder.
    assert {m["data"]["kind"] for m in sent if m["to"] not in {"ExpoPushToken[customer]"}} == {"visit_reminder"}
    assert remind() == []

    saved = expect(call(client, path, items, method="PUT", auth=customer))
    assert saved["keys"] and saved["ready_at"] is None and deliver(run) == []
    ready = expect(call(client, path, {**items, "ready": True}, method="PUT", auth=customer))
    assert ready["ready_at"]
    sent = {m["to"]: m["data"] for m in deliver(run)}
    assert sent["ExpoPushToken[customer]"]["stage"] == "closed"
    card = sent["ExpoPushToken[evaluator]"]
    assert (card["stage"], card["items"], card["target"]) == ("customer_ready", "keys,registration", booking)
    expect(call(client, path, {**items, "space": True, "ready": True}, method="PUT", auth=customer))
    assert deliver(run) == [] and remind() == []


def test_search_card_continues_as_the_trip_and_the_result_is_opt_in(live_home_market, monkeypatch):
    client, run, actors, slot, reviewers = live_home_market
    monkeypatch.setenv("EXPO_PUSH_ENABLED", "true")
    get_settings.cache_clear()
    customer, evaluator = actors["customer"], next(iter(reviewers.values()))

    async def offline(*_):
        from fastapi import HTTPException
        raise HTTPException(503, detail={"code": "MAPS_UNAVAILABLE"})

    from app.roles.evaluator import service
    monkeypatch.setattr(service, "shortest_driving_route", offline)
    monkeypatch.setattr(visit_details, "driving_route", offline)
    register(client, customer, "ExpoPushToken[new]", journey_card=True, journey_vehicle=True, journey_result=True)
    register(client, customer, "ExpoPushToken[old]", journey_card=True, card_version=0)
    register(client, evaluator, "ExpoPushToken[evaluator]")
    expect(call(client, "/evaluator/search/start", checkout.LOCATION, auth=evaluator))
    checkout.open_home_checkout(client, slot, customer)

    sent = deliver(run)
    [search] = [m["data"] for m in sent if m["to"] == "ExpoPushToken[new]"]
    assert search["stage"] == "searching" and search["vehicle"]
    assert not [m for m in sent if m["to"] == "ExpoPushToken[old]"]
    [message] = [m for m in sent if m["to"] == "ExpoPushToken[evaluator]"]
    offer = message["data"]
    assert "title" not in message and message["priority"] == "high" and offer["stage"] == "offer"
    assert offer["amount"] > 0 and offer["expires_at"] > offer["offered_at"] and offer["modality"] == "home"
    assert len(json.dumps(message)) < 4096

    bad = {"token": offer["answer"][:-3] + "abc", "accept": True}
    assert call(client, "/evaluator/offer-answers", bad).json()["code"] == "INVALID_OFFER_TOKEN"
    answer = expect(call(client, "/evaluator/offer-answers", {"token": offer["answer"], "accept": True}))
    assert answer["accepted"] and answer["status"] == "assigned" and answer["distance_meters"] is not None
    again = expect(call(client, "/evaluator/offer-answers", {"token": offer["answer"], "accept": True}))
    assert again["booking_id"] == answer["booking_id"]

    sent = deliver(run)
    [assigned] = [m["data"] for m in sent if m["to"] == "ExpoPushToken[new]"]
    assert assigned["stage"] == "assigned" and assigned["target"] == search["target"] and assigned["name"]
    assert [m["data"]["kind"] for m in sent if m["to"] == "ExpoPushToken[old]"] == ["live_booking"]

    booking = answer["booking_id"]
    expect(call(client, path_booking(booking) + "/location", fix(ORIGIN), method="PUT", auth=evaluator))
    trips = {m["to"]: m["data"] for m in deliver(run) if m["data"]["kind"] == "journey"}
    assert trips["ExpoPushToken[new]"]["replaces"] == search["target"] and trips["ExpoPushToken[new]"]["target"] == booking
    assert "replaces" not in trips["ExpoPushToken[old]"]

    expect(call(client, path_booking(booking) + "/arrival", auth=evaluator))
    fields = [{"key": key, "label": key, "kind": "check", "required": True} for key in ("motor", "frenos")]
    expect(call(client, f"/admin/service-types/{slot['service_type_id']}/inspection-templates",
                {"title": "Revisión", "fields": fields}, auth=actors["admin"]))
    draft = expect(call(client, f"/bookings/{booking}/inspection/start", auth=evaluator), 201)
    answers = {"motor": {"value": "pass"}, "frenos": {"value": "fail"}}
    draft = expect(call(client, f"/inspections/{draft['id']}", {"revision": draft["revision"], "answers": answers},
                        method="PATCH", auth=evaluator))
    expect(call(client, f"/inspections/{draft['id']}/submit", {"revision": draft["revision"]}, auth=evaluator))
    run(lambda db: db.execute(delete(PushDelivery)))

    async def publish(db):
        from app.modules.notifications.services.push import journey_push
        await db.execute(update(InspectionReport).values(status="ready", size_bytes=1, sha256="0" * 64, ready_at=now()))
        owner = await db.scalar(select(Quote.customer_id).join(InspectionRequest, InspectionRequest.quote_id == Quote.id))
        await journey_push(db, owner, UUID(booking), "report")

    run(publish)
    reports = {m["to"]: m["data"] for m in deliver(run)}
    assert (reports["ExpoPushToken[new]"]["passed"], reports["ExpoPushToken[new]"]["failed"]) == (1, 1)
    assert "passed" not in reports["ExpoPushToken[old]"]
    latest = expect(call(client, "/customer/active-state", method="GET", auth=customer))["latest_report"]
    assert (latest["booking_id"], latest["passed"], latest["failed"]) == (booking, 1, 1)


def test_offer_can_be_declined_from_the_card_and_an_unanswered_search_ends(live_home_market, monkeypatch):
    client, run, actors, slot, reviewers = live_home_market
    monkeypatch.setenv("EXPO_PUSH_ENABLED", "true")
    get_settings.cache_clear()
    customer, evaluator = actors["customer"], next(iter(reviewers.values()))
    register(client, customer, "ExpoPushToken[new]", journey_card=True)
    register(client, evaluator, "ExpoPushToken[evaluator]")
    expect(call(client, "/evaluator/search/start", checkout.LOCATION, auth=evaluator))
    quote = checkout.open_home_checkout(client, slot, customer)
    sent = {m["to"]: m["data"] for m in deliver(run)}
    assert "vehicle" not in sent["ExpoPushToken[new]"]
    declined = expect(call(client, "/evaluator/offer-answers",
                           {"token": sent["ExpoPushToken[evaluator]"]["answer"], "accept": False}))
    assert declined == {"accepted": False, "status": "declined", "booking_id": None, "distance_meters": None, "arrives_at": None}
    assert expect(call(client, "/evaluator/search", method="GET", auth=evaluator))["requests"] == []
    target = sent["ExpoPushToken[new]"]["target"]
    call(client, f"/checkouts/{target}/cancel", {"reason": "Ya no"}, auth=customer)
    stages = [m["data"]["stage"] for m in deliver(run) if m["to"] == "ExpoPushToken[new]"]
    assert stages and stages[-1] in {"closed", "unfulfilled"}
