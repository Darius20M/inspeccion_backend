import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.security import digest, now
from app.modules.auth.models.legal import LegalConsent, LegalPublication
from app.modules.auth.services import social
from app.modules.bookings.models.reschedule import BookingReschedule
from app.modules.bookings.routers import journey as journey_router
from app.modules.bookings.services import journey as journey_service
from app.modules.checkout.models.checkout import Checkout
from app.modules.checkout.services.fulfillment import run_round
from app.modules.inspections.services import inspection, report
from app.modules.notifications.models.push import PushDelivery
from app.modules.payments.models.payment import Payment
from app.modules.users.models.user import User
from app.workers.push_tasks import deliver_one
from tests.integration.test_authentication import PASSWORD, call, login, verified
from tests.integration.test_catalog_pricing import expect, marketplace, pytestmark, runtime
from tests.integration.test_checkout import LOCATION, confirm, inbox, live_home_market, open_home_checkout, publish
from tests.integration.test_independent_dispatch import dispatch_market
from tests.integration.test_inspections import fake_storage


@pytest.mark.parametrize("modality", ["home", "center"])
def test_move_scheduled_booking_preserves_payment_and_notifies(dispatch_market, monkeypatch, modality):
    client, run, actors, slot, reviewers = dispatch_market
    monkeypatch.setenv("EXPO_PUSH_ENABLED", "true")
    get_settings.cache_clear()
    customer = actors["customer"]
    for index, token in enumerate([customer, *reviewers.values()]):
        path = f"/me/push-devices/{uuid4()}"
        assert call(client, path, {"token": f"ExpoPushToken[device_{index}]"}, method="PUT", auth=token).status_code == 204
    publish(client, actors, slot, modality)
    quote = expect(call(client, "/checkout-quotes", {
        **slot, "modality": modality, "channel": "automatic", "timing": "scheduled", "location": LOCATION,
    }, auth=customer), 201)
    expect(confirm(client, quote["id"], customer), 201)
    offers = inbox(client, reviewers)
    assert offers
    winner, offer = next(iter(offers.items()))
    booking = expect(call(client, f"/checkout-offers/{offer['id']}/accept", auth=reviewers[winner]))
    assert booking["status"] == "assigned"
    booking_id = booking["booking_id"]
    booking_path = "/bookings/" + booking_id
    endpoint = booking_path + "/reschedule"
    checkout_path = f"/checkouts/{quote['id']}"
    original_booking = expect(call(client, booking_path, method="GET", auth=customer))
    original_checkout = expect(call(client, checkout_path, method="GET", auth=customer))
    assert call(client, endpoint, method="GET", auth=actors["outsider"]).status_code == 404
    future = datetime.fromisoformat(slot["starts_at"]) + timedelta(days=2)
    day = future.date().isoformat()
    slots = expect(call(client, endpoint + "?day=" + day, method="GET", auth=customer))
    start, original = slots["starts_at"][0], slots["current_start"]
    invalid = {"starts_at": start, "expected_starts_at": (future + timedelta(days=2)).isoformat()}
    assert call(client, endpoint, invalid, auth=customer).json()["code"] == "BOOKING_RESCHEDULE_CHANGED"
    first = datetime.fromisoformat(start)
    expect(call(client, "/me/calendar-blocks", {
        "starts_at": start, "ends_at": (first + timedelta(minutes=60)).isoformat(),
    }, auth=reviewers[winner]), 201)
    payload = {"starts_at": start, "expected_starts_at": original}
    assert call(client, endpoint, payload, auth=customer).json()["code"] == "BOOKING_RESCHEDULE_SLOT_UNAVAILABLE"
    payload["starts_at"] = slots["starts_at"][-1]
    updated = expect(call(client, endpoint, payload, auth=customer))
    assert updated["id"] == booking_id
    assert datetime.fromisoformat(updated["quote"]["starts_at"]) == datetime.fromisoformat(payload["starts_at"])
    assert updated["quote"]["total_minor"] == original_booking["quote"]["total_minor"]
    assert expect(call(client, endpoint, payload, auth=customer)) == updated
    checkout = expect(call(client, checkout_path, method="GET", auth=customer))
    assert checkout["payment"] == original_checkout["payment"]
    assert datetime.fromisoformat(checkout["starts_at"]) == datetime.fromisoformat(payload["starts_at"])
    [notice] = expect(call(client, "/evaluator/notifications", method="GET", auth=reviewers[winner]))["events"]
    assert notice["kind"] == "rescheduled" and notice["booking_id"] == booking_id
    assert datetime.fromisoformat(notice["starts_at"]) == datetime.fromisoformat(payload["starts_at"])

    async def inspect(db):
        history = await db.scalar(select(BookingReschedule).where(BookingReschedule.booking_id == UUID(booking_id)))
        assert history.previous_start == datetime.fromisoformat(original)
        assert await db.scalar(select(func.count()).select_from(BookingReschedule)) == 1
        payment = await db.get(Payment, UUID(quote["id"]))
        assert payment.status == "authorized" and payment.amount_minor >= updated["quote"]["total_minor"]
        events = (await db.scalars(select(PushDelivery).where(PushDelivery.kind == "rescheduled"))).all()
        assert len(events) == 1 and events[0].target_id == UUID(booking_id)

    run(inspect)


def test_scheduled_mobile_lifecycle_routes_push_and_delivers_report(dispatch_market, fake_storage, monkeypatch):
    client, run, actors, slot, reviewers = dispatch_market
    monkeypatch.setenv("EXPO_PUSH_ENABLED", "true")
    monkeypatch.setenv("REALTIME_SNAPSHOT_SECONDS", "25")
    get_settings.cache_clear()
    customer = actors["customer"]
    devices = {name: f"ExpoPushToken[{name}]" for name in ("customer", *reviewers)}
    for name, token in {"customer": customer, **reviewers}.items():
        assert call(client, f"/me/push-devices/{uuid4()}", {"token": devices[name]},
                    method="PUT", auth=token).status_code == 204

    sent = []

    def transport(request):
        assert request.url.path.endswith("/send")
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"data": {"status": "ok", "id": f"ticket-{len(sent)}"}})

    async def drain(db):
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as expo:
            while await deliver_one(db, expo):
                await db.flush()

    def notifications(name, kind):
        return [push["data"]["target"] for push in sent
                if push["to"] == devices[name] and push["data"]["kind"] == kind]

    publish(client, actors, slot, "home")
    quote = expect(call(client, "/checkout-quotes", {**slot, "modality": "home", "channel": "automatic",
        "timing": "scheduled", "location": LOCATION, "vehicle_description": "Toyota RAV4 2021",
    }, auth=customer), 201)
    checkout_id = quote["id"]
    expect(confirm(client, checkout_id, customer), 201)
    offers = inbox(client, reviewers)
    winner, offer = next(iter(offers.items()))
    evaluator = reviewers[winner]
    run(drain)
    assert notifications(winner, "scheduled_offer") == [checkout_id]
    assigned = expect(call(client, f"/checkout-offers/{offer['id']}/accept", auth=evaluator))
    assert assigned["status"] == "assigned"
    booking_id = assigned["booking_id"]
    path = f"/bookings/{booking_id}"
    run(drain)
    assert notifications("customer", "booking") == [booking_id]
    assert notifications(winner, "assigned") == [booking_id]

    new_day = (datetime.fromisoformat(slot["starts_at"]) + timedelta(days=2)).date().isoformat()
    move_url = path + "/reschedule"
    times = expect(call(client, f"{move_url}?day={new_day}", auth=customer, method="GET"))
    new_start = times["starts_at"][1]
    ticket = expect(call(client, "/customer/realtime-ticket", auth=customer))["ticket"]
    with ThreadPoolExecutor(max_workers=1) as pool, client.websocket_connect("/api/v1/customer/realtime") as socket:
        socket.send_json({"type": "authenticate", "ticket": ticket})
        initial = pool.submit(socket.receive_json).result(timeout=7)
        assert initial["reservations"][0]["booking_id"] == booking_id
        expect(call(client, move_url, {"starts_at": new_start, "expected_starts_at": times["current_start"]}, auth=customer))
        updated = pool.submit(socket.receive_json).result(timeout=7)
        assert datetime.fromisoformat(updated["reservations"][0]["display_at"]) == datetime.fromisoformat(new_start)
    [evaluator_booking] = expect(call(client, "/me/assigned-bookings", auth=evaluator, method="GET"))
    assert evaluator_booking["id"] == booking_id
    assert datetime.fromisoformat(evaluator_booking["quote"]["starts_at"]) == datetime.fromisoformat(new_start)
    run(drain)
    assert notifications("customer", "booking_updated") == [booking_id]
    assert notifications(winner, "rescheduled") == [booking_id]

    clock = datetime.fromisoformat(new_start)
    for module in (journey_router, journey_service, inspection, report):
        monkeypatch.setattr(module, "now", lambda: clock)
    journey_path = path + "/journey"
    route_fix = {**LOCATION, "latitude": LOCATION["latitude"] + .004, "accuracy_meters": 12}
    expect(call(client, journey_path + "/location", route_fix, auth=evaluator, method="PUT"))
    in_route = expect(call(client, journey_path, auth=customer, method="GET"))
    assert in_route["status"] == "en_route" and in_route["position"]["latitude"] == route_fix["latitude"]
    clock += timedelta(seconds=4)
    expect(call(client, journey_path + "/location", {**LOCATION, "accuracy_meters": 12},
                auth=evaluator, method="PUT"))
    arrived = expect(call(client, journey_path, auth=customer, method="GET"))
    assert arrived["status"] == "arrived" and arrived["position"] is None
    assert expect(call(client, journey_path + "/arrival", auth=evaluator))["status"] == "arrived"
    run(drain)
    assert notifications("customer", "arrival") == [booking_id]

    template = f"/admin/service-types/{slot['service_type_id']}/inspection-templates"
    expect(call(client, template, {"title": "Prueba móvil", "required_photos": 0,
         "fields": [{"key": "brakes", "label": "Frenos", "kind": "check"}]}, auth=actors["admin"]))
    draft = expect(call(client, path + "/inspection/start", auth=evaluator), 201)
    [active] = expect(call(client, "/me/active-reservations", auth=customer, method="GET"))
    assert active["status"] == "in_progress" and active["booking_id"] == booking_id
    legacy_detail = f"/inspection-requests/{active['request_id']}"
    detail = expect(call(client, legacy_detail, auth=customer, method="GET"))
    assert detail["company_id"] is None and detail["booking_id"] == booking_id
    assert call(client, legacy_detail, auth=actors["outsider"], method="GET").status_code == 404
    assert expect(call(client, journey_path, auth=customer, method="GET"))["status"] == "in_progress"
    inspection_path = f"/inspections/{draft['id']}"
    saved = expect(call(client, inspection_path, {"revision": draft["revision"], "answers": {"brakes": {"value": "pass"}}},
                        auth=evaluator, method="PATCH"))
    payload = {"revision": saved["revision"]}
    assert expect(call(client, inspection_path + "/submit", payload, auth=evaluator))["status"] == "submitted"
    assert expect(call(client, inspection_path + "/submit", payload, auth=evaluator))["status"] == "submitted"
    assert expect(call(client, "/me/active-reservations", auth=customer, method="GET")) == []
    assert expect(call(client, journey_path, auth=customer, method="GET"))["status"] == "completed"
    run(drain)
    assert notifications("customer", "report") == []
    assert run(report.render_pending_report)
    run(drain)
    assert notifications("customer", "report") == [booking_id]
    pdf = call(client, inspection_path + "/report/file", auth=customer, method="GET")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF-")
    assert call(client, inspection_path + "/report/file", auth=actors["outsider"], method="GET").status_code == 404


def test_legal_and_social_callback_are_versioned_and_single_use(runtime, monkeypatch):
    client, run, messages = runtime
    verified(client, messages, "publisher@example.com")
    timestamp = now()

    async def seed(db):
        publisher = await db.scalar(select(User).where(User.email == "publisher@example.com"))
        db.add(LegalPublication(version="v1", terms_url="https://example.com/terms-v1",
                               privacy_url="https://example.com/privacy-v1", published_at=timestamp, published_by=publisher.id))

    run(seed)
    publication = expect(call(client, "/auth/legal", method="GET"))["publication"]
    assert publication["version"] == "v1"
    registration = {"email": "legal-customer@example.com", "full_name": "Cliente Legal", "account_type": "customer",
                    "password1": PASSWORD, "password2": PASSWORD, "phone": "+18092345678"}
    assert call(client, "/auth/register", registration).json()["code"] == "LEGAL_CONSENT_REQUIRED"
    assert call(client, "/auth/register", {**registration, "legal_version": "v1"}).status_code == 202
    for key, value in {"SOCIAL_CALLBACK_ORIGIN": "https://api.example.com", "GOOGLE_CLIENT_ID": "client-one",
                       "GOOGLE_CLIENT_SECRET": "test-client-secret"}.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()

    async def identity(provider, attempt, code, apple_user):
        assert provider == "google" and code == "a-provider-code" and attempt.nonce
        return "verified-subject", "social-customer@example.com", "Cliente Social"
    monkeypatch.setattr(social, "exchange_identity", identity)
    proof = "fixture-proof-secret-" + "a" * 40
    start = expect(call(client, "/auth/social/google/start", {"target": "mobile", "proof_hash": digest(proof)}))
    original = parse_qs(urlsplit(start["authorization_url"]).query)
    assert original["code_challenge_method"] == ["S256"]
    [state] = original["state"]
    callback = "/api/v1/auth/social/google/callback"
    done = client.get(callback, params={"state": state, "code": "a-provider-code"}, follow_redirects=False)
    assert done.status_code == 303 and done.headers["location"].startswith("chequeao://social-callback?")
    assert client.get(callback, params={"state": state, "code": "a-provider-code"}, follow_redirects=False).status_code == 400
    endpoint = "/auth/social/google/finish"
    body = {"state": state, "proof": proof}
    assert call(client, endpoint, {**body, "proof": "wrong-" + "x" * 32}).status_code == 400
    assert call(client, endpoint, body).json()["code"] == "LEGAL_CONSENT_REQUIRED"
    tokens = expect(call(client, endpoint, {**body, "legal_version": "v1"}))
    assert expect(call(client, "/me", method="GET", auth=tokens["access_token"]))["email"] == "social-customer@example.com"
    assert call(client, endpoint, body).status_code == 400

    async def inspect(db):
        assert await db.scalar(select(func.count()).select_from(LegalConsent)) == 2

    run(inspect)


def test_evaluator_push_only_on_live_offer(live_home_market, monkeypatch):
    client, run, actors, slot, reviewers = live_home_market
    monkeypatch.setenv("EXPO_PUSH_ENABLED", "true")
    monkeypatch.setenv("EXPO_PUSH_EVALUATOR_ONLY", "true")
    get_settings.cache_clear()
    customer = actors["customer"]
    evaluator = next(iter(reviewers.values()))
    for actor, enabled in [(customer, False), (evaluator, True)]:
        assert expect(call(client, "/me/push-devices/availability", auth=actor, method="GET")) == {
            "available": enabled, "journey_activity": False}
        registration = call(client, f"/me/push-devices/{uuid4()}", {"token": "ExpoPushToken[androidtest]"},
                            method="PUT", auth=actor)
        assert registration.status_code == (204 if enabled else 403)

    presence = expect(call(client, "/evaluator/search/start", LOCATION, auth=evaluator))
    fresh = expect(call(client, "/evaluator/search/location", {**LOCATION, "search_id": presence["search_id"]},
                        method="PUT", auth=evaluator))
    assert fresh["active"] and fresh["search_id"] == presence["search_id"]
    checkout = open_home_checkout(client, slot, customer)
    sent = []

    def expo_transport(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"data": {"status": "ok", "id": "test-ticket"}})

    async def drain(db):
        from app.modules.notifications.services.push import enqueue_push
        offer = await db.scalar(select(PushDelivery).where(PushDelivery.kind == "offer"))
        assert offer is not None
        await enqueue_push(db, {offer.user_id}, "customer_message", uuid4())
        assert await db.scalar(select(func.count()).select_from(PushDelivery)) == 1
        async with httpx.AsyncClient(transport=httpx.MockTransport(expo_transport)) as expo:
            assert await deliver_one(db, expo)
            await db.flush()
            assert not await deliver_one(db, expo)

    run(drain)
    assert len(sent) == 1
    assert sent[0]["data"]["target"] == checkout["id"] and sent[0]["data"]["kind"] == "offer"
    assert sent[0]["priority"] == "high" and sent[0]["channelId"] == "citas"
    assert sent[0]["to"] == "ExpoPushToken[androidtest]"
    assert set(sent[0]["data"]) == {"kind", "target", "recipient"}


def test_live_push_follows_latest_booking_and_expires_without_duplicates(live_home_market, monkeypatch):
    client, run, actors, slot, reviewers = live_home_market
    monkeypatch.setenv("EXPO_PUSH_ENABLED", "true")
    get_settings.cache_clear()
    customer, outsider = actors["customer"], actors["outsider"]
    for token, name in ((customer, "customer"), (outsider, "outsider")):
        assert call(client, f"/me/push-devices/{uuid4()}", {"token": f"ExpoPushToken[{name}]"},
                    method="PUT", auth=token).status_code == 204

    sent = []

    def expo_transport(request):
        assert request.url.path.endswith("/send")
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"data": {"status": "ok", "id": f"ticket-{len(sent)}"}})

    async def drain(db):
        async with httpx.AsyncClient(transport=httpx.MockTransport(expo_transport)) as expo:
            while await deliver_one(db, expo):
                await db.flush()

    first, second = tuple(reviewers)[:2]
    expect(call(client, "/evaluator/search/start", LOCATION, auth=reviewers[first]))
    checkout = open_home_checkout(client, slot, customer)
    checkout_id = checkout["id"]

    def accept(handle):
        offer = inbox(client, reviewers)[handle]
        path = f"/checkout-offers/{offer['id']}/accept"
        assigned = expect(call(client, path, auth=reviewers[handle]))
        assert expect(call(client, path, auth=reviewers[handle])) == assigned
        return assigned["booking_id"]

    def cancel(booking_id, handle):
        path = f"/bookings/{booking_id}/cancel-live"
        for _ in range(2):
            result = expect(call(client, path, {"reason": "No puedo continuar con la cita"}, auth=reviewers[handle]))
            assert result["status"] == "cancelled"

    def tick_worker(*, expired=False):
        async def tick(db):
            checkout = await db.get_one(Checkout, UUID(checkout_id))
            checkout.next_action_at = now() - timedelta(seconds=1)
            if expired:
                checkout.deadline = checkout.next_action_at
            await db.flush()
            assert await run_round(db)
        run(tick)

    original = accept(first)
    cancel(original, first)
    run(drain)
    assert [message["data"]["kind"] for message in sent] == ["live_replacing"]
    expect(call(client, "/evaluator/search/start", LOCATION, auth=reviewers[second]))
    tick_worker()
    replacement = accept(second)
    run(drain)
    assert replacement != original
    assert [message["data"]["kind"] for message in sent] == ["live_replacing", "live_booking"]

    private_message = "Estoy en la entrada, no incluir en el aviso"
    expect(call(client, f"/bookings/{replacement}/messages", {"body": private_message}, auth=reviewers[second]), 201)
    run(drain)
    chat_push = sent.pop()
    assert chat_push["to"] == "ExpoPushToken[customer]"
    assert chat_push["data"] == {"kind": "customer_message", "target": replacement,
                                 "recipient": sent[-1]["data"]["recipient"]}
    assert private_message not in json.dumps(chat_push)

    cancel(replacement, second)
    tick_worker(expired=True)
    run(drain)
    assert [message["data"]["kind"] for message in sent] == ["live_replacing", "live_booking", "live_unfulfilled"]
    for message in sent:
        assert message["to"] == "ExpoPushToken[customer]"
        assert message["data"]["target"] == checkout_id
        assert set(message["data"]) == {"kind", "target", "recipient"}


def test_push_receipt_retires_unregistered_device(runtime, monkeypatch):
    from app.modules.notifications.models.push import PushDevice
    from app.modules.notifications.services.push import enqueue_push

    client, run, messages = runtime
    verified(client, messages, "receiver@example.com")
    token = login(client, "receiver@example.com")["access_token"]
    monkeypatch.setenv("EXPO_PUSH_ENABLED", "true")
    get_settings.cache_clear()
    assert call(client, f"/me/push-devices/{uuid4()}", {"token": "ExpoPushToken[mocked_device]"},
                method="PUT", auth=token).status_code == 204
    target = uuid4()
    outbound = []

    def transport(request):
        outbound.append(json.loads(request.content))
        if request.url.path.endswith("/send"):
            return httpx.Response(200, json={"data": {"status": "ok", "id": "fixture-ticket"}})
        return httpx.Response(200, json={"data": {"fixture-ticket": {"status": "error",
                                                                    "details": {"error": "DeviceNotRegistered"}}}})

    async def exercise(db):
        user_id = await db.scalar(select(User.id).where(User.email == "receiver@example.com"))
        for _ in range(2):
            await enqueue_push(db, {user_id}, "report", target)
        assert await db.scalar(select(func.count()).select_from(PushDelivery)) == 1
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as transport_client:
            assert await deliver_one(db, transport_client)
            job = await db.scalar(select(PushDelivery))
            assert job.ticket == "fixture-ticket"
            job.next_attempt = now()
            await db.flush()
            assert await deliver_one(db, transport_client)
        assert outbound[0]["data"] == {"kind": "report", "target": str(target), "recipient": str(user_id)}
        assert outbound[-1] == {"ids": ["fixture-ticket"]}
        await db.flush()
        assert await db.get(PushDevice, "ExpoPushToken[mocked_device]") is None

    run(exercise)
