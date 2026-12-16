from uuid import UUID

import pytest
from cryptography.fernet import Fernet

from app.core.config import get_settings
from app.integrations.payments import dlocal_go_sandbox as gateway
from app.modules.payments.models.payment import DLocalSavedCard
from tests.integration import test_checkout as checkout
from tests.integration.test_authentication import call
from tests.integration.test_catalog_pricing import expect

pytestmark = checkout.pytestmark
runtime = checkout.runtime
marketplace = checkout.marketplace
dispatch_market = checkout.dispatch_market
live_home_market = checkout.live_home_market


@pytest.mark.parametrize(("issuer", "requested_tier", "saved_tier"), [
    ("banreservas", "gold", "gold"),
    ("bhd", "gold", None),
    (None, None, None),
])
def test_card_setup_and_saved_payment(live_home_market, monkeypatch, issuer, requested_tier, saved_tier):
    client, run, actors, slot, _ = live_home_market
    customer, outsider = actors["customer"], actors["outsider"]
    for key, value in {
        "PAYMENT_SIMULATION_ENABLED": "false", "DLOCAL_GO_SANDBOX_ENABLED": "true",
        "DLOCAL_GO_SANDBOX_API_KEY": "sandbox-key", "DLOCAL_GO_SANDBOX_SECRET_KEY": "sandbox-secret",
        "DLOCAL_GO_SMARTFIELDS_KEY": "public-sdk-key", "DLOCAL_GO_CARD_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "DLOCAL_GO_SANDBOX_PUBLIC_ORIGIN": "https://api.example.com",
        "DLOCAL_GO_SANDBOX_NATIVE_CARD_ORIGIN": "https://preview.example.com",
        "DLOCAL_GO_SANDBOX_WEB_ORIGIN": "https://app.example.com",
    }.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    order = None
    posts = []

    async def provider(method, path, data=None, **kwargs):
        nonlocal order
        if method == "POST":
            posts.append(path)
        if path == "/v1/cards":
            assert data["token"] == "CV-one-time-test" and data["cardholder_last_name"] == "Prueba"
            assert data["country"] == "DO" and not {"number", "cvv", "setup_code", "issuer", "card_tier", "bin"} & data.keys()
            return {"card_token": "CID-private-test-token", "brand": "VI", "last4": "4242",
                    "expiration_month": "12", "expiration_year": "2032"}
        if method == "POST" and path == "/v1/payments":
            assert data["card_token"] == "CID-private-test-token" and data["capture"] is False
            order = {"id": "DP-SAVED-1", "order_id": data["order_id"], "currency": "DOP", "country": "DO",
                     "amount": data["amount"], "authorized_amount": data["amount"], "status": "PENDING"}
        assert order is not None
        return order

    monkeypatch.setattr(gateway, "request", provider)
    init = expect(call(client, "/me/payment-methods/cards/start", auth=customer))
    assert init["capture_url"].startswith("https://api.example.com/api/v1/payment/card-setup?")
    native = expect(call(client, "/me/payment-methods/cards/start?client=native", auth=customer))
    assert native["capture_url"].startswith("https://preview.example.com/api/v1/payment/card-setup?")
    form, code = native["capture_url"].removeprefix("https://preview.example.com").split("#")
    page = client.get(form)
    assert page.status_code == 200 and "public-sdk-key" in page.text and "sandbox-secret" not in page.text
    form = form.split("?")[0]
    headers = {"Origin": "https://preview.example.com"}
    data = {"setup_code": code, "country": "DO", "token": "CV-one-time-test", "cardholder_first_name": "Tarjeta",
            "cardholder_last_name": "Prueba", "cardholder_document_type": "CIE", "cardholder_document": "00100000009",
            "cardholder_email": "qa@example.com"}
    assert client.post(form, json=data, headers={"Origin": "https://unapproved.example.com"}).status_code == 503
    assert client.post(form, json={**data, "number": "4242424242424242"}, headers=headers).status_code == 422
    assert client.post(form, json={**data, "bin": "424242"}, headers=headers).status_code == 422
    assert client.post(form, json={**data, "issuer": "unrecognized"}, headers=headers).status_code == 422
    if issuer:
        data["issuer"] = issuer
    if requested_tier:
        data["card_tier"] = requested_tier
    card_id = expect(client.post(form, json=data, headers=headers))["id"]
    assert expect(client.post(form, json=data, headers=headers))["id"] == card_id
    [card] = expect(call(client, "/me/payment-methods", auth=customer, method="GET"))
    assert (card["id"], card["label"], card["last4"], card["live"]) == (card_id, "Visa", "4242", True)
    assert card["holder_name"] == "Tarjeta Prueba"
    assert card.get("issuer") == issuer
    assert card.get("card_tier") == saved_tier
    assert "CID-private-test-token" not in str(card)
    assert expect(call(client, "/me/payment-methods", auth=outsider, method="GET")) == []

    async def simulate_legacy_card(db):
        stored_card = await db.get_one(DLocalSavedCard, UUID(card_id))
        stored_card.holder_name = None

    run(simulate_legacy_card)
    holder_path = f"/me/payment-methods/cards/{card_id}/holder"
    holder = {"holder_name": "  Tarjeta  Prueba  "}
    assert call(client, holder_path, holder, auth=outsider, method="PATCH").status_code == 404
    assert call(client, holder_path, {"holder_name": "   "}, auth=customer, method="PATCH").status_code == 422
    assert expect(call(client, holder_path, holder, auth=customer, method="PATCH")) == card
    assert expect(call(client, holder_path, holder, auth=customer, method="PATCH")) == card
    assert expect(call(client, "/me/payment-methods", auth=customer, method="GET")) == [card]

    def quote(account):
        return expect(call(client, "/checkout-quotes", {**slot, "starts_at": None, "modality": "home", "channel": "automatic",
                           "timing": "now", "location": checkout.LOCATION}, auth=account), 201)["id"]

    other_quote = quote(outsider)
    assert call(client, f"/checkout-quotes/{other_quote}/saved-card/{card_id}", auth=outsider).status_code == 404
    quote_id = quote(customer)
    pay = f"/checkout-quotes/{quote_id}/saved-card/{card_id}"
    assert expect(call(client, pay, auth=customer))["ready"]
    assert expect(call(client, pay, auth=customer))["ready"]
    assert posts == ["/v1/cards", "/v1/payments"]
    paid = expect(checkout.confirm(client, UUID(quote_id), customer, "dlocal_go_sandbox"), 201)
    assert paid["payment"]["status"] == "authorized"
