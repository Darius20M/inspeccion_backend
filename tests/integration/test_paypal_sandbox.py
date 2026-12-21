from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest

from app.core.config import get_settings
from app.core.security import now
from app.integrations.payments import paypal_sandbox as gateway
from app.modules.checkout.models.checkout import Checkout
from app.modules.ledger.models.entry import PaymentEntry
from app.modules.payments.models.payment import PayPalSandboxOrder
from app.modules.payments.services import payment
from tests.integration import test_checkout as checkout
from tests.integration.test_authentication import call
from tests.integration.test_catalog_pricing import expect

pytestmark = checkout.pytestmark
runtime = checkout.runtime
marketplace = checkout.marketplace
dispatch_market = checkout.dispatch_market
live_home_market = checkout.live_home_market


@pytest.mark.parametrize("finish", ["capture", "cancel", "cancellation_fee"])
def test_paypal_sandbox_checkout(live_home_market, monkeypatch, finish):
    client, run, actors, slot, reviewers = live_home_market
    for key, value in {
        "PAYPAL_SANDBOX_ENABLED": "true", "PAYPAL_SANDBOX_CLIENT_ID": "test-client",
        "PAYPAL_SANDBOX_CLIENT_SECRET": "test-secret", "PAYPAL_SANDBOX_PUBLIC_ORIGIN": "https://api.dev.example",
        "PAYPAL_SANDBOX_WEB_ORIGIN": "https://app.dev.example",
        "PAYPAL_SANDBOX_DOP_PER_USD": "60",
    }.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()

    customer = actors["customer"]
    if finish == "cancellation_fee":
        monkeypatch.setenv("CANCELLATION_FEES_TEST_ENABLED", "true")
        get_settings.cache_clear()
        checkout.publish(client, actors, slot, "home", cancellation={"cap_minor": 60_000})
    quote = expect(call(client, "/checkout-quotes", {
        **slot, "starts_at": None, "modality": "home", "channel": "automatic", "timing": "now",
        "location": checkout.LOCATION, "vehicle_description": "Toyota RAV4 2021",
    }, auth=customer), 201)
    assert quote["paypal_sandbox_available"]
    quote_id = UUID(quote["id"])
    if finish == "cancellation_fee":
        assert call(client, f"/checkout-quotes/{quote_id}/cancellation-acceptance",
                    {"policy_id": quote["cancellation_policy_id"]}, method="PUT", auth=customer).status_code == 204
    approved = False
    amount = None
    captured_usd_minor = 0
    paths = []
    hold_available = True
    void_available = False
    orders_path = "/v2/checkout/orders"
    order_path = orders_path + "/ORDER-TEST"
    capture_path = "/v2/payments/authorizations/HOLD-TEST/capture"
    void_path = "/v2/payments/authorizations/HOLD-TEST/void"
    approval_url = "https://www.sandbox.paypal.com/checkoutnow?token=ORDER-TEST"

    async def sandbox_request(method, path, *, payload=None, operation="", **_):
        nonlocal amount, captured_usd_minor
        paths.append((method, path))
        if path == orders_path:
            assert operation == "create" and payload["intent"] == "AUTHORIZE"
            [unit] = payload["purchase_units"]
            assert unit["reference_id"] == str(quote_id)
            amount = unit["amount"]
            assert amount["currency_code"] == "USD"
            assert payload["payment_source"]["paypal"]["experience_context"]["return_url"] == (
                "https://api.dev.example/api/v1/payment/paypal-sandbox/return?client=web"
            )
            return {"id": "ORDER-TEST", "links": [{"rel": "payer-action", "href": approval_url}]}
        if path == order_path:
            return {
                "id": "ORDER-TEST", "status": "APPROVED" if approved else "PAYER_ACTION_REQUIRED",
                "purchase_units": [{"reference_id": str(quote_id), "amount": amount}],
            }
        if path == order_path + "/authorize":
            assert approved
            hold = {"id": "HOLD-TEST", "status": "CREATED", "amount": amount if hold_available else {
                **amount, "currency_code": "EUR",
            }}
            return {"id": "ORDER-TEST", "status": "COMPLETED", "purchase_units": [{
                "reference_id": str(quote_id), "payments": {"authorizations": [hold]},
            }]}
        if path == capture_path:
            assert payload["amount"]["currency_code"] == "USD" and payload["final_capture"]
            assert Decimal(payload["amount"]["value"]) <= Decimal(amount["value"])
            captured_usd_minor = int(Decimal(payload["amount"]["value"]) * 100)
            return {"id": "CAPTURE-TEST", "status": "COMPLETED", "amount": payload["amount"]}
        if path == void_path:
            if not void_available:
                raise gateway.unavailable()
            return {}
        if path == "/v2/payments/authorizations/HOLD-TEST" and method == "GET":
            return {"id": "HOLD-TEST", "status": "CREATED", "amount": amount}
        pytest.fail(f"Unexpected gateway call: {method} {path}")

    monkeypatch.setattr(gateway, "request", sandbox_request)
    path = f"/checkout-quotes/{quote_id}/paypal-sandbox"
    def confirm():
        return checkout.confirm(client, quote_id, customer, "paypal_sandbox")

    assert call(client, path, auth=actors["outsider"]).status_code == 404
    order = expect(call(client, path, auth=customer))
    assert order["approval_url"] == approval_url and order["usd_minor"] > 0
    assert order["return_url"] == "https://app.dev.example/paypal-retorno"
    assert expect(call(client, path, auth=customer)) == order
    assert paths == [("POST", orders_path)]
    callback = call(client, "/payment/paypal-sandbox/return?token=forged&PayerID=test", method="GET")
    assert callback.status_code == 200 and callback.headers["cache-control"] == "no-store"
    callback_path = "/api/v1/payment/paypal-sandbox/return?token=ORDER-TEST&PayerID=test"
    returned = client.get(callback_path, follow_redirects=False)
    assert returned.status_code == 303
    assert returned.headers["location"] == f"https://app.dev.example/paypal-retorno?status=returned&checkoutId={quote_id}"
    cancelled = client.get(callback_path + "&client=native&cancelled=true", follow_redirects=False)
    assert cancelled.headers["location"] == f"chequeao://paypal-retorno?status=cancelled&checkoutId={quote_id}"
    assert paths == [("POST", orders_path)]
    assert expect(confirm(), 409)["code"] == "PAYPAL_APPROVAL_REQUIRED"
    checkout_path = f"/checkouts/{quote_id}"
    assert call(client, checkout_path, auth=customer, method="GET").status_code == 404

    approved = True
    hold_available = False
    assert confirm().status_code == 503
    assert call(client, checkout_path, auth=customer, method="GET").status_code == 404
    hold_available = True
    if finish != "cancel":
        evaluator_token = next(iter(reviewers.values()))
        expect(call(client, "/evaluator/search/start", checkout.LOCATION, auth=evaluator_token))
    confirmed = expect(confirm(), 201)
    assert confirmed["payment"]["status"] == "authorized"
    assert confirmed["payment"]["mode"] == "paypal_sandbox"
    assert expect(confirm()) == confirmed

    if finish != "cancel":
        available = checkout.inbox(client, reviewers)
        evaluator, offer = next(iter(available.items()))
        booking = expect(call(client, f"/checkout-offers/{offer['id']}/accept", auth=reviewers[evaluator]))

        if finish == "cancellation_fee":
            from app.modules.checkout.services import cancellation
            monkeypatch.setattr(cancellation, "now", lambda: now() + timedelta(minutes=6))
            journey = f"/bookings/{booking['booking_id']}"
            fee = expect(call(client, journey + "/cancellation-preview", method="GET", auth=customer))["fee_minor"]
            assert 0 < fee < quote["price"]["total_minor"]
            expect(call(client, journey + "/cancel-live", {"accepted_fee_minor": fee}, auth=customer))
            run(payment.process_paypal_release)
            run(payment.process_paypal_release)
            [settlement] = expect(call(client, "/admin/test-payment-settlements", method="GET", auth=actors["admin"]))
            assert settlement["status"] == "pending" and settlement["amount_minor"] == (fee * 8 + 5) // 10
            kind = "cancellation_fee"
        else:
            async def capture(db):
                assigned = await db.get_one(Checkout, quote_id)
                assert assigned.status == "assigned" and assigned.request_id is not None
                await payment.capture_request(db, assigned.request_id)

            run(capture)
            kind = "capture"
        assert paths.count(("POST", capture_path)) == 1

        async def verify_ledger(db):
            entry = await db.get_one(PaymentEntry, (quote_id, kind))
            assert entry.amount_minor > 0 and entry.provider_minor == entry.processor_minor == 0

        run(verify_ledger)
        expected = "captured"
    else:
        cancelled = expect(call(client, f"{checkout_path}/cancel", auth=customer))
        assert cancelled["status"] == "cancelled" and cancelled["payment"]["status"] == "authorized"
        run(payment.process_paypal_release)
        assert paths.count(("POST", void_path)) == 1

        async def retry_due(db):
            row = await db.get_one(PayPalSandboxOrder, quote_id)
            assert row.release_due_at > now()
            row.release_due_at = now()

        run(retry_due)
        void_available = True
        run(payment.process_paypal_release)
        run(payment.process_paypal_release)
        assert paths.count(("POST", void_path)) == 2
        expected = "released"

    detail = expect(call(client, f"/me/activity-checkouts/{quote_id}/payment", auth=customer, method="GET"))
    assert detail["mode"] == "paypal_sandbox" and detail["method_brand"] == "paypal"
    assert detail["status"] == expected and detail["receipt_available"] is (expected == "captured")
    assert detail["paypal_usd_minor"] == captured_usd_minor
    assert call(client, f"/admin/simulated-payments/{quote_id}", auth=actors["admin"], method="GET").status_code == 404
