from uuid import UUID

from cryptography.fernet import Fernet

from app.core.config import get_settings
from app.integrations.payments import cardnet_vault as gateway
from app.modules.payments.models.payment import CardnetQAAccount, CardnetQACard
from tests.integration import test_checkout as checkout_tests
from tests.integration.test_authentication import call
from tests.integration.test_catalog_pricing import expect

pytestmark = checkout_tests.pytestmark
runtime = checkout_tests.runtime
marketplace = checkout_tests.marketplace
dispatch_market = checkout_tests.dispatch_market


def test_cardnet_saves_safe_metadata_and_keeps_tokens_private(dispatch_market, monkeypatch):
    client, run, actors, _, _ = dispatch_market
    key = Fernet.generate_key()
    for name, value in {
        "CARDNET_QA_ENABLED": "true",
        "CARDNET_QA_PUBLIC_ORIGIN": "https://qa.example",
        "CARDNET_QA_VAULT_PUBLIC_KEY": "sandbox-public-fixture",
        "CARDNET_QA_VAULT_PRIVATE_KEY": "sandbox-private-fixture",
        "CARDNET_QA_VAULT_ENCRYPTION_KEY": key.decode(),
    }.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    provider = {"CustomerId": 6513, "CaptureURL": "https://labservicios.cardnet.com.do/servicios/tokens/v1/Capture",
                "UniqueID": "UI_cardnet-fixture", "PaymentProfiles": []}
    called = []
    second_token = "CT__mastercard-test-secret"

    async def customer(path="", payload=None, *, activating=False):
        called.append((path, payload))
        if path == "":
            provider["CommerceCustomerId"] = payload["CommerceCustomerId"]
        if activating:
            assert payload == {"Token": second_token, "ActivationCode": "123456"}
            provider["PaymentProfiles"][1]["Enabled"] = True
        return provider

    monkeypatch.setattr(gateway, "customer", customer)
    card_path = "/me/payment-methods/cardnet-qa"
    owner, outsider = actors["customer"], actors["outsider"]
    assert expect(call(client, card_path, auth=owner, method="GET")) == {"available": True, "cards": []}
    assert call(client, card_path + "/start", {"cvv": "123"}, auth=owner).status_code == 422
    start = expect(call(client, card_path + "/start", auth=owner))
    assert start["capture_url"].startswith(provider["CaptureURL"] + "?")
    assert "sandbox-private" not in start["capture_url"]
    assert "example.invalid" in called[0][1]["Email"]
    provider["PaymentProfiles"] = [
        {"PaymentProfileId": 41, "Brand": "Visa", "Token": "CT__visa-test-secret", "Enabled": True,
         "Last4": "4582", "Expiration": "209908", "Pan": "4111111111111111", "CVV": "123"},
        {"PaymentProfileId": 42, "Brand": "Mastercard", "Token": second_token, "Enabled": False,
         "Last4": 15, "Expiration": "209912"},
    ]
    response = call(client, card_path + "/sync", auth=owner)
    first, second = expect(response)["cards"]
    assert (first["brand"], first["last4"], first["expiry_month"], first["expiry_year"], first["is_default"]) == (
        "Visa", "4582", 8, 2099, True,
    )
    assert (second["last4"], second["status"], second["is_default"]) == ("0015", "pending", False)
    assert all(secret not in response.text for secret in (second_token, "4111111111111111", "gateway_customer_id", "Token", "CVV"))
    assert expect(call(client, card_path, auth=outsider, method="GET"))["cards"] == []
    default = f"{card_path}/{second['id']}/default"
    activate = f"{card_path}/{second['id']}/activate"
    assert call(client, default, auth=owner).status_code == 409
    assert call(client, activate, {"code": "123456"}, auth=outsider).status_code == 404
    assert expect(call(client, activate, {"code": "123456"}, auth=owner))["cards"][1]["status"] == "active"
    assert [row["is_default"] for row in expect(call(client, default, auth=owner))["cards"]] == [False, True]
    assert expect(call(client, card_path + "/sync", auth=owner))["cards"][1]["is_default"]

    async def verify_storage(db):
        row = await db.get_one(CardnetQACard, UUID(second["id"]))
        assert row.encrypted_token != second_token
        assert Fernet(key).decrypt(row.encrypted_token.encode()).decode() == second_token
        account = await db.get_one(CardnetQAAccount, row.customer_id)
        assert account.gateway_customer_id == 6513 and account.default_profile_id == 42

    run(verify_storage)
