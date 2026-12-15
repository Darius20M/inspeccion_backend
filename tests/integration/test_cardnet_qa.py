from uuid import UUID, uuid4

from app.core.config import get_settings
from app.integrations.payments import cardnet_qa
from app.modules.checkout.models.checkout import Checkout
from app.modules.payments.models.payment import CardnetQAAttempt, Payment
from tests.integration import test_checkout as checkout_tests
from tests.integration.test_authentication import call
from tests.integration.test_catalog_pricing import expect

pytestmark = checkout_tests.pytestmark
runtime = checkout_tests.runtime
marketplace = checkout_tests.marketplace
dispatch_market = checkout_tests.dispatch_market
live_home_market = checkout_tests.live_home_market


def test_hosted_qa_checks_cardnet_before_marking_a_test_authorized(live_home_market, monkeypatch):
    client, run, actors, slot, _ = live_home_market
    monkeypatch.setenv("CARDNET_QA_ENABLED", "true")
    monkeypatch.setenv("CARDNET_QA_PUBLIC_ORIGIN", "https://api.qa.example")
    get_settings.cache_clear()
    customer, outsider = actors["customer"], actors["outsider"]
    session_id = f"sess-{uuid4().hex}"
    session_key = "chequeao-test-session-key"
    operations = []

    def gateway(path, payload=None):
        operations.append((path, payload))
        if path == "/sessions":
            return {"SESSION": str(session_id), "session-key": session_key}
        sent = operations[0][1]
        return {
            "OrdenID": sent["OrdenId"], "TransactionID": sent["TransactionId"],
            "ResponseCode": "00", "AuthorizationCode": "005964", "TxToken": "txn-test",
            "CreditCardNumber": "411111______1111",
        }

    monkeypatch.setattr(cardnet_qa, "request_json", gateway)
    quote = expect(call(client, "/checkout-quotes", {
        **slot, "starts_at": None, "modality": "home", "channel": "automatic", "timing": "now",
        "location": checkout_tests.LOCATION, "vehicle_description": "Toyota RAV4 2021",
    }, auth=customer), 201)
    assert quote["cardnet_qa_available"]
    path = f"/checkout-quotes/{quote['id']}/cardnet-qa"
    assert call(client, path, auth=outsider).status_code == 404
    assert call(client, path, {"card-number": "4111111111111111"}, auth=customer).status_code == 422
    created = expect(call(client, path, auth=customer))
    assert created["status"] == "pending"
    assert created == expect(call(client, path, auth=customer))
    assert len(operations) == 1
    assert operations[0][1]["Amount"] == f"{quote['price']['total_minor']:012d}"
    assert operations[0][1]["TransactionType"] == "0100"
    launch = client.get(created["launch_url"].removeprefix("https://api.qa.example"))
    assert launch.status_code == 200 and launch.headers["cache-control"] == "no-store"
    assert cardnet_qa.HOSTED_CHECKOUT in launch.text and str(session_id) in launch.text and session_key not in launch.text

    callback = call(client, "/payment/cardnet-qa/return", {"ResponseCode": "00", "TxToken": "forged"})
    assert callback.status_code == 200 and len(operations) == 1

    async def assert_storage(db, status):
        attempt = await db.get(CardnetQAAttempt, UUID(created["launch_url"].rsplit("/", 1)[-1]))
        assert attempt.status == status
        if status == "pending":
            assert attempt.encrypted_session_key and session_key not in attempt.encrypted_session_key
        else:
            assert attempt.encrypted_session_key is None
        assert await db.get(Payment, UUID(quote["id"])) is None
        assert await db.get(Checkout, UUID(quote["id"])) is None

    run(lambda db: assert_storage(db, "pending"))
    assert call(client, path + "/check", auth=outsider).status_code == 404
    confirmed = expect(call(client, path + "/check", auth=customer))
    assert confirmed == {"status": "authorized", "launch_url": None, "response_code": "00"}
    assert confirmed == expect(call(client, path + "/check", auth=customer))
    assert len(operations) == 2
    run(lambda db: assert_storage(db, "authorized"))
