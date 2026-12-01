from uuid import UUID, uuid4

from app.modules.vehicles.models.vehicle import VehicleModel
from tests.integration import test_checkout as checkout
from tests.integration.test_authentication import call
from tests.integration.test_catalog_pricing import expect

pytestmark = checkout.pytestmark
runtime = checkout.runtime
marketplace = checkout.marketplace
dispatch_market = checkout.dispatch_market
simulator = checkout.simulator


def test_catalog_paginates_searches_and_uses_server_category_for_quotes(dispatch_market):
    client, run, actors, slot, _ = dispatch_market
    model_id = uuid4()
    async def seed(db):
        db.add_all([
            VehicleModel(id=model_id, make="Toyota", model="Corolla", category_code="sedan",
                         priority=2, search_text="toyota corolla toyotacorolla"),
            VehicleModel(id=uuid4(), make="Mazda", model="CX-9", category_code="suv",
                         priority=0, search_text="mazda cx 9 mazdacx9"),
            VehicleModel(id=uuid4(), make="Mazda", model="CX-3", category_code="suv",
                         priority=1, search_text="mazda cx 3 mazdacx3"),
        ])
    run(seed)

    first = expect(call(client, "/vehicle-models?limit=1", method="GET"))
    assert first["items"][0]["model"] == "CX-9"
    second = expect(call(client, f"/vehicle-models?limit=1&after={first['next_cursor']}", method="GET"))
    assert second["items"][0]["model"] == "CX-3"
    [result] = expect(call(client, "/vehicle-models?q=m%C3%A1zda+cx3", method="GET"))["items"]
    assert result["category_code"] == "suv"
    assert UUID(result["vehicle_class_id"]) != UUID(slot["vehicle_class_id"])

    customer = actors["customer"]
    checkout.publish(client, actors, slot, "home")
    criteria = {
        **slot, "modality": "home", "timing": "scheduled", "channel": "automatic", "location": checkout.LOCATION,
        "vehicle_model_id": str(model_id), "vehicle_year": 2018,
    }
    mismatch = call(client, "/checkout-quotes", {**criteria, "vehicle_model_id": result["id"]}, auth=customer)
    assert mismatch.status_code == 422 and mismatch.json()["code"] == "VEHICLE_MODEL_CATEGORY_MISMATCH"
    blank_year = call(client, "/checkout-quotes", {**criteria, "vehicle_year": None}, auth=customer)
    assert blank_year.status_code == 422
    quote = expect(call(client, "/checkout-quotes", criteria, auth=customer), 201)
    confirmed = expect(checkout.confirm(client, quote["id"], customer), 201)
    assert confirmed["vehicle_description"] == "Toyota Corolla 2018"
