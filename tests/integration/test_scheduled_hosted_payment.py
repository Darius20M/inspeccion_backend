from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID

from app.core.config import get_settings
from app.integrations.payments import dlocal_go_sandbox as gateway
from app.modules.checkout.services import cancellation, fulfillment, scheduled_payment
from app.modules.payments.services import payment
from tests.integration import test_checkout as checkout_tests
from tests.integration.test_authentication import call
from tests.integration.test_catalog_pricing import expect

pytestmark = checkout_tests.pytestmark
runtime = checkout_tests.runtime
marketplace = checkout_tests.marketplace
dispatch_market = checkout_tests.dispatch_market


def test_scheduled_checkout_notifies_before_hosted_authorization(dispatch_market, monkeypatch):
    client, run, actors, slot, reviewers = dispatch_market
    customer = actors["customer"]
    for key, value in {
        "SCHEDULED_HOSTED_PAYMENT_ENABLED": "true", "PAYMENT_SIMULATION_ENABLED": "true",
        "CANCELLATION_FEES_TEST_ENABLED": "true",
        "DLOCAL_GO_SANDBOX_ENABLED": "true", "DLOCAL_GO_SANDBOX_API_KEY": "sandbox-key",
        "DLOCAL_GO_SANDBOX_SECRET_KEY": "sandbox-secret",
        "DLOCAL_GO_SANDBOX_PUBLIC_ORIGIN": "https://api.example.test",
        "DLOCAL_GO_SANDBOX_WEB_ORIGIN": "https://app.example.test",
    }.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    checkout_tests.publish(client, actors, slot, "center", cancellation={"cap_minor": 60_000})
    inputs = {**slot, "modality": "center", "channel": "direct", "timing": "scheduled", "location": checkout_tests.LOCATION}
    options = expect(call(client, "/checkout-search", inputs, auth=customer))["options"]
    selected = next(option for option in options if option["provider_name"] in reviewers)
    quote = expect(call(client, "/checkout-quotes", selected["quote_input"], auth=customer), 201)
    assert quote["scheduled_payment_available"] and not quote["simulated_payment_available"]
    identifier = UUID(quote["id"])
    endpoint = f"/checkout-quotes/{identifier}/dlocal-go-sandbox"
    detail_endpoint = f"/me/activity-checkouts/{identifier}"
    starts_at = datetime.fromisoformat(quote["starts_at"])
    monkeypatch.setattr(scheduled_payment, "now", lambda: starts_at - timedelta(hours=25))
    assert checkout_tests.confirm(client, identifier, customer, "pay_later").json()["code"] == "CANCELLATION_POLICY_ACCEPTANCE_REQUIRED"
    assert call(client, f"/checkout-quotes/{identifier}/cancellation-acceptance",
                {"policy_id": quote["cancellation_policy_id"]}, method="PUT", auth=customer).status_code == 204
    saved = expect(checkout_tests.confirm(client, identifier, customer, "pay_later"), 201)
    assert saved["status"] == "awaiting_payment" and saved["payment"] is None
    assert expect(checkout_tests.confirm(client, identifier, customer, "pay_later")) == saved
    assert expect(call(client, detail_endpoint, auth=customer, method="GET"))["payment_options"] == []
    assert expect(call(client, endpoint, auth=customer), 409)["code"] == "SCHEDULE_PAYMENT_WINDOW_CLOSED"
    assert expect(call(client, "/evaluator/scheduled-checkout-offers", auth=reviewers[selected["provider_name"]], method="GET")) == []

    reminders = []

    async def notify(db, users, kind, target_id, **kwargs):
        reminders.append((kind, target_id))

    monkeypatch.setattr(fulfillment, "enqueue_push", notify)
    with monkeypatch.context() as clock:
        clock.setattr(fulfillment, "now", lambda: starts_at - timedelta(hours=6))
        assert run(fulfillment.run_round)
        assert not run(fulfillment.run_round)
    assert reminders == [("scheduled_payment_due", identifier)]
    monkeypatch.setattr(scheduled_payment, "now", lambda: starts_at - timedelta(hours=6))
    assert "dlocal_go_sandbox" in expect(call(client, detail_endpoint, auth=customer, method="GET"))["payment_options"]
    amount = Decimal(quote["price"]["total_minor"]) / 100
    reference = None
    captured = None

    async def provider(method, path, data=None):
        nonlocal captured, reference
        if path == "/v1/payments":
            reference = data["order_id"]
        elif path.endswith("/capture"):
            captured = Decimal(str(data["amount"]))
        return {"id": "DP-SCHEDULED", "order_id": reference, "currency": "DOP", "country": "DO",
                "amount": amount, "authorized_amount": amount, "status": "PAID" if captured is not None else "PENDING",
                "captured_amount": captured,
                "redirect_url": "https://checkout-sbx.dlocalgo.com/validate/scheduled"}

    monkeypatch.setattr(gateway, "request", provider)
    expect(call(client, endpoint, auth=customer))
    paid = expect(checkout_tests.confirm(client, identifier, customer, "dlocal_go_sandbox"))
    assert paid["payment"]["status"] == "authorized"
    assert paid["status"] != "awaiting_payment"
    assert expect(call(client, detail_endpoint, auth=customer, method="GET"))["payment_options"] == []

    evaluator = reviewers[selected["provider_name"]]
    [offer] = expect(call(client, "/evaluator/scheduled-checkout-offers", auth=evaluator, method="GET"))
    booking = expect(call(client, f"/checkout-offers/{offer['id']}/accept", auth=evaluator))
    monkeypatch.setattr(cancellation, "now", lambda: starts_at - timedelta(minutes=30))
    journey = f"/bookings/{booking['booking_id']}"
    preview = expect(call(client, journey + "/cancellation-preview", auth=customer, method="GET"))
    assert preview["stage"] == "late_reservation" and 0 < preview["fee_minor"] < quote["price"]["total_minor"]
    expect(call(client, journey + "/cancel-live", {"accepted_fee_minor": preview["fee_minor"]}, auth=customer))
    run(payment.process_dlocal_release)
    run(payment.process_dlocal_release)
    assert captured == Decimal(preview["fee_minor"]) / 100
    [row] = expect(call(client, "/admin/test-payment-settlements", method="GET", auth=actors["admin"]))
    assert row["status"] == "pending" and row["amount_minor"] == (preview["fee_minor"] * 8 + 5) // 10
