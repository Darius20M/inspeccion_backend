import json
from datetime import timedelta
from uuid import uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import func, select, update

from app.core.config import get_settings
from app.core.security import now
from app.integrations.apns import Apns
from app.modules.notifications.models.push import JourneyActivity, PushDelivery, PushDevice
from app.modules.notifications.services.journey_activity import close_channel
from app.workers.push_tasks import deliver_one
from tests.integration.test_authentication import call
from tests.integration.test_booking_journey import ORIGIN, fix, path_booking
from tests.integration.test_catalog_pricing import expect, marketplace, pytestmark, runtime
from tests.integration.test_checkout import live_home_market
from tests.integration.test_independent_dispatch import dispatch_market
from tests.integration.test_journey_card import trip

START_TOKEN = "ab" * 40
ASSETS = "file:///private/var/mobile/Containers/Shared/AppGroup/1/ExpoWidgets/"


@pytest.fixture
def iphone(trip, monkeypatch):
    client, run, actors, slot, evaluator, booking, _ = trip
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    for name, value in {"APNS_BUNDLE_ID": "com.example.app", "APNS_TEAM_ID": "TEAM", "APNS_KEY_ID": "KEY",
                        "APNS_PRIVATE_KEY": pem.decode().replace("\n", "\\n")}.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    customer = actors["customer"]
    assert expect(call(client, "/me/push-devices/availability", method="GET", auth=customer))["journey_activity"]
    body = {"token": "ExpoPushToken[iphone]", "journey_vehicle": True,
            "journey_activity": {"token": START_TOKEN, "language": "en", "assets": ASSETS}}
    path = f"/me/push-devices/{uuid4()}"
    assert call(client, path, {**body, "journey_activity": {"token": "../x" * 10}}, method="PUT", auth=customer).status_code == 422
    assert call(client, path, body, method="PUT", auth=customer).status_code == 204
    replies = {}

    def drain():
        apple, notices = [], []

        def apns(request):
            claims = jwt.decode(request.headers["authorization"].removeprefix("bearer "), key.public_key(), algorithms=["ES256"])
            assert claims["iss"] == "TEAM"
            apple.append((request.method, request.url.host, request.url.path, request.headers, json.loads(request.content or "{}")))
            if request.url.path in replies:
                status, reason = replies[request.url.path]
                return httpx.Response(status, json={"reason": reason})
            if request.url.path.endswith("/channels"):
                return httpx.Response(201 if request.method == "POST" else 204, headers={"apns-channel-id": "Y2hhbm5lbA=="})
            return httpx.Response(200)

        def expo(request):
            message = json.loads(request.content)
            if message["to"] == "ExpoPushToken[iphone]":
                notices.append(message["data"]["kind"])
            return httpx.Response(200, json={"data": {"status": "ok", "id": "ticket"}})

        async def deliver(db):
            jobs = await db.scalars(select(PushDelivery).where(PushDelivery.ticket.is_(None), PushDelivery.next_attempt.is_not(None))
                                    .order_by(PushDelivery.next_attempt))
            for index, job in enumerate(list(jobs)):
                job.next_attempt = now() - timedelta(seconds=60 - index)
            await db.flush()
            async with httpx.AsyncClient(transport=httpx.MockTransport(expo)) as notifier, \
                    httpx.AsyncClient(transport=httpx.MockTransport(apns)) as transport:
                service = Apns(transport)
                while await deliver_one(db, notifier, service):
                    await db.flush()
                while await close_channel(db, service):
                    await db.flush()

        run(deliver)
        return apple, notices

    return client, run, actors, evaluator, booking, drain, replies


def test_iphone_card_starts_updates_and_ends_without_waking_the_app(iphone):
    client, run, actors, evaluator, booking, drain, _ = iphone
    expect(call(client, path_booking(booking) + "/location", fix(ORIGIN), method="PUT", auth=evaluator))
    [(method, host, path, _, body), start], notices = drain()
    assert (method, host, path) == ("POST", "api-manage-broadcast.push.apple.com", "/1/apps/com.example.app/channels")
    assert body == {"message-storage-policy": 1, "push-type": "LiveActivity"} and notices == []
    _, host, path, headers, body = start
    assert (host, path) == ("api.push.apple.com", "/3/device/" + START_TOKEN)
    assert headers["apns-topic"] == "com.example.app.push-type.liveactivity" and headers["apns-push-type"] == "liveactivity"
    aps = body["aps"]
    assert aps["event"] == "start" and aps["input-push-channel"] == "Y2hhbm5lbA==" and aps["alert"]["title"].startswith("Your")
    assert aps["attributes-type"] == "LiveActivityAttributes" and aps["stale-date"] > aps["timestamp"]
    props = json.loads(aps["content-state"]["props"])
    assert aps["content-state"]["name"] == "SeguimientoCita"
    assert (props["stage"], props["minutes"], props["language"], props["assets"]) == ("en_route", 12, "en", ASSETS)
    assert set(props) <= {"stage", "name", "minutes", "updated", "vehicle", "model", "language", "url", "assets"}
    assert len(json.dumps(body)) < 4096

    expect(call(client, path_booking(booking) + "/arrival", auth=evaluator))
    [(_, _, path, headers, body)], notices = drain()
    assert path == "/4/broadcasts/apps/com.example.app" and headers["apns-channel-id"] == "Y2hhbm5lbA=="
    assert body["aps"]["event"] == "update" and "alert" not in body["aps"] and notices == ["arrival"]
    assert json.loads(body["aps"]["content-state"]["props"])["stage"] == "arrived"

    expect(call(client, f"/bookings/{booking}/cancel-live", {"reason": "Cambio de planes"}, auth=actors["customer"]))
    [(_, _, _, _, body)], _ = drain()
    assert body["aps"]["event"] == "end" and body["aps"]["dismissal-date"] < now().timestamp()

    run(lambda db: db.execute(update(JourneyActivity).values(close_after=now() - timedelta(seconds=1))))
    [(method, _, path, _, _)], _ = drain()
    assert (method, path) == ("DELETE", "/1/apps/com.example.app/channels")
    assert run(lambda db: db.scalar(select(func.count()).select_from(JourneyActivity))) == 0


def test_expired_iphone_token_is_forgotten_and_outages_retry(iphone):
    client, run, _, evaluator, booking, drain, replies = iphone
    start = "/3/device/" + START_TOKEN
    replies[start] = (503, "ServiceUnavailable")
    expect(call(client, path_booking(booking) + "/location", fix(ORIGIN), method="PUT", auth=evaluator))
    assert len(drain()[0]) == 2
    replies[start] = (410, "Unregistered")
    # The channel created before the outage is reused.
    assert [entry[2] for entry in drain()[0]] == [start]
    assert run(lambda db: db.scalar(select(PushDevice.activity_token).where(PushDevice.token == "ExpoPushToken[iphone]"))) is None


def test_offer_activity_opens_and_ends_with_the_answer(iphone, monkeypatch):
    from app.modules.checkout.models.checkout import CheckoutOffer
    from app.modules.notifications.services.journey_activity import close_offer, deliver_offer

    run, calls = iphone.run if hasattr(iphone, "run") else iphone[1], []

    class Recorder:
        async def create_channel(self):
            return "canal"

        async def start(self, token, aps, expires_at):
            calls.append(aps)

        async def broadcast(self, channel, aps, expires_at, *, urgent):
            calls.append(aps)

    async def scenario(db):
        device = await db.scalar(select(PushDevice).where(PushDevice.activity_token.is_not(None)))
        offer = await db.scalar(select(CheckoutOffer).where(CheckoutOffer.status == "accepted"))
        job = PushDelivery(token=device.token, event_key=f"offer:{offer.id}", user_id=device.user_id, kind="offer",
                           target_id=offer.checkout_id, expires_at=now() + timedelta(seconds=45), attempts=0)
        card = {"stage": "offer", "offer": str(offer.id), "vehicle": "Hyundai Tucson", "answer": "secreto", "offered_at": 1, "expires_at": 2}
        for _ in range(2):
            assert await deliver_offer(db, Recorder(), job, device, card, now())
        await db.flush()
        closing = await db.scalar(select(PushDelivery).where(PushDelivery.kind == "offer_closed"))
        await close_offer(db, Recorder(), closing, device, now())
        await db.rollback()

    run(scenario)
    start, end = calls
    assert start["event"] == "start" and "secreto" not in json.dumps(start) and start["stale-date"] == 2
    assert end["event"] == "end" and "offer_accepted" in json.dumps(end)
