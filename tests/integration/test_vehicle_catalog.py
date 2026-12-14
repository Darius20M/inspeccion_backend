from uuid import UUID, uuid4

from app.integrations.storage import client as storage
from app.modules.vehicles.models.vehicle import VehicleModel
from tests.integration import test_checkout as checkout
from tests.integration.test_authentication import call
from tests.integration.test_catalog_pricing import expect

pytestmark = checkout.pytestmark
runtime = checkout.runtime
marketplace = checkout.marketplace
dispatch_market = checkout.dispatch_market
simulator = checkout.simulator


def test_catalog_paginates_searches_and_uses_server_category_for_quotes(dispatch_market, monkeypatch):
    client, run, actors, slot, _ = dispatch_market
    model_id = uuid4()
    photo_name = "a" * 64 + ".webp"
    photo_path = f"/vehicle-models/photos/models/{photo_name}"
    photo_key = "vehicle-catalog/models/" + photo_name
    signed_url = "https://catalog.r2.cloudflarestorage.com/signed-image"
    signed_keys = []

    def sign(key, expires_in):
        signed_keys.append((key, expires_in))
        return signed_url

    monkeypatch.setattr(storage, "inline_image_url", sign)

    async def seed(db):
        db.add_all([
            VehicleModel(id=model_id, make="Toyota", model="Corolla", category_code="sedan",
                         priority=2, search_text="toyota corolla toyotacorolla", photo_key=photo_key),
            VehicleModel(id=uuid4(), make="Mazda", model="CX-9", category_code="suv",
                         priority=0, search_text="mazda cx 9 mazdacx9", photo_key=photo_key),
            VehicleModel(id=uuid4(), make="Mazda", model="CX-3", category_code="suv",
                         priority=1, search_text="mazda cx 3 mazdacx3"),
        ])
    run(seed)

    first = expect(call(client, "/vehicle-models?limit=1", method="GET"))
    assert first["items"][0]["model"] == "CX-9"
    assert first["items"][0]["photo_url"] == photo_path
    image_request = client.build_request("GET", f"/api/v1{photo_path}")
    del image_request.headers["app-key"]
    thumbnail = client.send(image_request, follow_redirects=False)
    assert thumbnail.status_code == 307 and thumbnail.headers["location"] == signed_url
    assert client.get(f"/api/v1/vehicle-models/photos/inspections/{photo_name}").status_code == 404
    assert signed_keys == [(storage.project_prefix() + photo_key, 300)]
    second = expect(call(client, f"/vehicle-models?limit=1&after={first['next_cursor']}", method="GET"))
    assert second["items"][0]["model"] == "CX-3"
    assert second["items"][0]["photo_url"] is None
    [result] = expect(call(client, "/vehicle-models?q=m%C3%A1zda+cx3", method="GET"))["items"]
    assert result["category_code"] == "suv"
    assert UUID(result["vehicle_class_id"]) != UUID(slot["vehicle_class_id"])

    customer = actors["customer"]
    criteria = {
        **slot, "modality": "home", "timing": "scheduled", "channel": "automatic", "location": checkout.LOCATION,
        "vehicle_model_id": str(model_id), "vehicle_year": 2018,
    }
    with_vin = {**criteria, "vin": "JTDBU4EE9B9123456"}
    for request in (criteria, with_vin):
        unavailable = call(client, "/checkout-quotes", request, auth=customer)
        assert unavailable.status_code == 409 and unavailable.json()["code"] == "CHECKOUT_POLICY_REQUIRED"
    checkout.publish(client, actors, slot, "home")
    mismatch = call(client, "/checkout-quotes", {**criteria, "vehicle_model_id": result["id"]}, auth=customer)
    assert mismatch.status_code == 422 and mismatch.json()["code"] == "VEHICLE_MODEL_CATEGORY_MISMATCH"
    blank_year = call(client, "/checkout-quotes", {**criteria, "vehicle_year": None}, auth=customer)
    assert blank_year.status_code == 422
    quote = expect(call(client, "/checkout-quotes", criteria, auth=customer), 201)
    vin_quote = expect(call(client, "/checkout-quotes", with_vin, auth=customer), 201)
    assert vin_quote["price"] == quote["price"]
    confirmed = expect(checkout.confirm(client, quote["id"], customer), 201)
    assert confirmed["vehicle_description"] == "Toyota Corolla 2018"
    [scheduled_card] = expect(call(client, "/me/scheduled-checkouts", auth=customer, method="GET"))
    assert scheduled_card["vehicle_photo_url"] == photo_path
