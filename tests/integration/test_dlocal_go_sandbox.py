import hashlib
import hmac
import json
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.core.security import now
from app.integrations.payments import dlocal_go_sandbox as gateway
from app.modules.auth.models.authentication import AuthRateLimit
from app.modules.checkout.models.checkout import Checkout
from app.modules.payments.models.payment import DLocalAbandonedOrder, DLocalGoSandboxOrder
from app.modules.payments.services import dlocal_go_sandbox, payment
from tests.integration import test_checkout as checkout_tests
from tests.integration.test_authentication import call
from tests.integration.test_catalog_pricing import expect

pytestmark = checkout_tests.pytestmark
runtime = checkout_tests.runtime
marketplace = checkout_tests.marketplace
dispatch_market = checkout_tests.dispatch_market
live_home_market = checkout_tests.live_home_market


@pytest.mark.parametrize("operation", ["capture", "release", "cancel_pending", "cancel_unstarted"])
def test_dlocal_routes_new_payments_and_preserves_existing_checkouts(live_home_market, monkeypatch, operation):
    client, run, actors, slot, reviewers = live_home_market
    customer, admin = actors["customer"], actors["admin"]
    for key, value in {
        "DLOCAL_GO_SANDBOX_ENABLED": "true", "DLOCAL_GO_SANDBOX_API_KEY": "sandbox-key",
        "DLOCAL_GO_SANDBOX_SECRET_KEY": "sandbox-secret", "DLOCAL_GO_SANDBOX_PUBLIC_ORIGIN": "https://api.example.test",
        "DLOCAL_GO_SANDBOX_WEB_ORIGIN": "https://app.example.test",
        "PAYMENT_SIMULATION_ENABLED": "true",
    }.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    routing = "/admin/payment-routing"
    assert call(client, routing, auth=customer, method="GET").status_code == 403
    settings = {"primary_card": "dlocal_go_sandbox", "paypal_enabled": False, "dlocal_go_enabled": True}
    assert expect(call(client, routing, settings, auth=admin, method="PUT"))["primary_card"] == "dlocal_go_sandbox"
    if operation == "capture":
        expect(call(client, "/evaluator/search/start", checkout_tests.LOCATION, auth=next(iter(reviewers.values()))))
    q_input = {**slot, "starts_at": None, "modality": "home", "channel": "automatic", "timing": "now",
               "location": checkout_tests.LOCATION, "vehicle_description": "Toyota RAV4 2021"}
    quote = expect(call(client, "/checkout-quotes", q_input, auth=customer), 201)
    assert quote["dlocal_go_sandbox_available"] is True and quote["primary_card_provider"] == "dlocal_go_sandbox"
    identifier = UUID(quote["id"])
    monkeypatch.setenv("PAYMENT_SIMULATION_IMMEDIATE_ENABLED", "false")
    get_settings.cache_clear()
    hosted_quote = expect(call(client, "/checkout-quotes", q_input, auth=customer), 201)
    assert hosted_quote["simulated_payment_available"] is False
    assert expect(checkout_tests.confirm(client, UUID(hosted_quote["id"]), customer, "sim_approved"),
                  503)["code"] == "PAYMENT_SIMULATION_DISABLED"
    payment_id = "DP-12345"
    stored = {"id": payment_id, "currency": "DOP", "country": "DO",
              "amount": Decimal(quote["price"]["total_minor"]) / 100, "status": "PENDING",
              "redirect_url": "https://checkout-sbx.dlocalgo.com/validate/testing"}
    operations = []

    async def simulate(method, path, data=None):
        if method == "POST":
            operations.append(path)
        if path == "/v1/payments":
            assert data["order_id"].startswith(f"chequeao-{identifier}-")
            stored["order_id"] = data["order_id"]
            assert data["country"] == "DO" and data["capture"] is False and data["payment_type"] == "CREDIT_CARD"
            assert data["notification_url"] == "https://api.example.test/api/v1/payment/dlocal-go-sandbox/webhook"
        elif path.endswith("/capture"):
            stored["status"] = "PAID"
            stored["captured_amount"] = Decimal(str(data["amount"]))
        elif path.endswith("/cancel"):
            stored["status"] = "CANCELLED"
        return dict(stored)

    monkeypatch.setattr(gateway, "request", simulate)
    start = f"/checkout-quotes/{identifier}/dlocal-go-sandbox"
    assert call(client, start, auth=actors["outsider"]).status_code == 404
    first = expect(call(client, start, auth=customer))
    assert first["return_url"] == "https://app.example.test/paypal-retorno"
    assert expect(call(client, start, auth=customer)) == first
    assert operations == ["/v1/payments"]
    pending_path = "/me/pending-card-payment"
    assert expect(call(client, pending_path, auth=customer, method="GET")) == {
        "quote_id": str(identifier), "resumable": True, "expires_at": quote["expires_at"], "cancelling": False,
    }
    assert expect(call(client, pending_path, auth=actors["outsider"], method="GET")) is None

    def confirm(account=customer, method="dlocal_go_sandbox"):
        return checkout_tests.confirm(client, identifier, account, method)

    assert expect(confirm(method="sim_approved"), 409)["code"] == "PAYMENT_ATTEMPT_PENDING"
    assert expect(confirm(), 409)["code"] == "DLOCAL_GO_APPROVAL_REQUIRED"
    replacement = expect(call(client, "/checkout-quotes", q_input, auth=customer), 201)
    assert expect(call(client, f"/checkout-quotes/{replacement['id']}/dlocal-go-sandbox", auth=customer),
                  409)["code"] == "PAYMENT_ATTEMPT_PENDING"
    cancel = f"{start}/cancel"
    if operation == "cancel_unstarted":
        async def set_shared_write_count(db, count):
            limits = await db.scalars(select(AuthRateLimit).where(AuthRateLimit.scope == "auth_write_ip"))
            for limit in limits:
                limit.count = count
                limit.window_end = now() + timedelta(minutes=1)

        run(lambda db: set_shared_write_count(db, get_settings().auth_write_ip_limit))
        assert expect(confirm(), 429)["code"] == "RATE_LIMITED"
        expect(call(client, "/customer/realtime-ticket", auth=customer))

        stored["status_detail"] = "CREATED"
        assert expect(call(client, cancel, auth=customer)) == {"status": "cancelled"}
        run(lambda db: set_shared_write_count(db, 0))
        assert expect(call(client, pending_path, auth=customer, method="GET")) is None
        old_attempt = stored["order_id"]
        callback = f"/api/v1/payment/dlocal-go-sandbox/return?checkout_id={identifier}&attempt={old_attempt}"
        assert "status=cancelled" in client.get(callback, follow_redirects=False).headers["location"]
        stored["status_detail"] = "PENDING_PAYMENT"
        stored["authorized_amount"] = stored["amount"]
        run(dlocal_go_sandbox.reconcile_abandoned)
        assert operations.count(f"/v1/payments/{payment_id}/cancel") == 1

        async def archived(db):
            return await db.get_one(DLocalAbandonedOrder, payment_id)

        assert run(archived).reconcile_at is None
        stored.update(id="DP-67890", status="PENDING", status_detail="CREATED")
        stored.pop("authorized_amount")
        expect(call(client, start, auth=customer))
        assert stored["order_id"] != old_attempt
        assert "status=cancelled" in client.get(callback, follow_redirects=False).headers["location"]
        return
    if operation == "cancel_pending":
        assert call(client, cancel, auth=actors["outsider"]).status_code == 404
        assert expect(call(client, cancel, auth=customer)) == {"status": "cancelling"}
        pending = expect(call(client, pending_path, auth=customer, method="GET"))
        assert pending["cancelling"] and not pending["resumable"]
        assert expect(call(client, start, auth=customer), 409)["code"] == "PAYMENT_CANCELLATION_PENDING"
        stored["authorized_amount"] = stored["amount"]
        assert expect(confirm(), 409)["code"] == "PAYMENT_CANCELLATION_PENDING"
        assert expect(confirm(method="sim_approved"), 409)["code"] == "PAYMENT_ATTEMPT_PENDING"

        async def wake_release(db):
            order = await db.get_one(DLocalGoSandboxOrder, identifier)
            order.release_due_at = now()

        run(wake_release)
        run(payment.process_dlocal_release)
        assert operations.count(f"/v1/payments/{payment_id}/cancel") == 1
        assert expect(call(client, cancel, auth=customer)) == {"status": "cancelled"}
        assert expect(call(client, pending_path, auth=customer, method="GET")) is None
        return
    expect(call(client, routing, {**settings, "primary_card": "simulated", "dlocal_go_enabled": False},
                auth=admin, method="PUT"))
    assert expect(call(client, start, auth=customer)) == first
    stored["authorized_amount"] = stored["amount"]
    stored["status_detail"] = "PENDING_PAYMENT"
    assert expect(confirm(), 201)["payment"]["mode"] == "dlocal_go_sandbox"
    assert expect(confirm())["payment"]["status"] == "authorized"
    assert expect(call(client, cancel, auth=customer), 409)["code"] == "PAYMENT_ALREADY_CONFIRMED"
    assert expect(call(client, pending_path, auth=customer, method="GET")) is None

    hook = "/api/v1/payment/dlocal-go-sandbox/webhook"
    body = json.dumps({"payment_id": payment_id}).encode()
    signature = hmac.new(b"sandbox-secret", b"sandbox-key" + body, hashlib.sha256).hexdigest()
    headers = {"Authorization": f"V2-HMAC-SHA256, Signature: {signature}"}
    assert client.post(hook, content=body + b" ", headers=headers).status_code == 401
    assert client.post(hook, content=body, headers=headers).status_code == 204

    if operation == "release":
        expect(call(client, f"/checkouts/{identifier}/cancel", auth=customer))
        run(payment.process_dlocal_release)
        run(payment.process_dlocal_release)
        assert operations.count(f"/v1/payments/{payment_id}/cancel") == 1
        expected = "released"
    else:
        evaluator, offer = next(iter(checkout_tests.inbox(client, reviewers).items()))
        expect(call(client, f"/checkout-offers/{offer['id']}/accept", auth=reviewers[evaluator]))

        async def finish(db):
            assigned = await db.get_one(Checkout, identifier)
            assert assigned.request_id is not None
            await payment.capture_request(db, assigned.request_id)

        run(finish)
        expected = "captured"
        settlements = "/admin/test-payment-settlements"
        [record] = expect(call(client, settlements, auth=admin, method="GET"))
        assert record["checkout_id"] == str(identifier) and record["status"] == "pending"
        assert record["provider_name"]
        transfer = f"{settlements}/{identifier}/record-transfer"
        assert expect(call(client, transfer, {"reference": "QA-2026-0001"}, auth=admin),
                      409)["code"] == "SETTLEMENT_APPROVAL_REQUIRED"
        assert expect(call(client, f"{settlements}/{identifier}/approve", auth=admin))["status"] == "approved"
        paid = expect(call(client, transfer, {"reference": "QA-2026-0001"}, auth=admin))
        assert paid["status"] == "paid" and paid["mode"] == "sandbox"
        repeated = expect(call(client, transfer, {"reference": "QA-2026-0001"}, auth=admin))
        assert datetime.fromisoformat(paid.pop("paid_at")) == datetime.fromisoformat(repeated.pop("paid_at"))
        assert paid == repeated
    detail = expect(call(client, f"/me/activity-checkouts/{identifier}/payment", auth=customer, method="GET"))
    assert detail["status"] == expected and detail["mode"] == "dlocal_go_sandbox"
