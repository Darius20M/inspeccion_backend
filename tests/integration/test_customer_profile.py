from base64 import b64decode, b64encode
from io import BytesIO

from PIL import Image

from tests.integration import test_catalog_pricing as catalog
from tests.integration.test_authentication import call
from tests.integration.test_catalog_pricing import expect

pytestmark = catalog.pytestmark
runtime = catalog.runtime
marketplace = catalog.marketplace


def test_customer_profile_uses_private_role_and_account_identity(marketplace):
    client, _, _, actors, *_ = marketplace
    path = "/customer/profile"
    owner, other, evaluator = (actors[role] for role in ("customer", "outsider", "independent"))

    def read(token):
        return call(client, path, auth=token, method="GET")

    def save(payload, token=owner):
        return call(client, path, payload, auth=token, method="PUT")

    initial = {"full_name": "customer", "phone": None, "city": None, "photo": None}
    assert expect(read(owner)) == initial
    assert read(None).status_code == 401
    assert read(evaluator).status_code == 403
    assert save({"full_name": "Otro nombre"}, evaluator).status_code == 403
    assert save({"full_name": "   "}).status_code == 422
    assert save({"full_name": "Nombre", "phone": "llamarme"}).status_code == 422
    assert save({"full_name": "Nombre", "email": "new@example.com"}).status_code == 422
    invalid = expect(save({"full_name": "Nombre", "photo": "no-es-una-imagen"}), 422)
    assert invalid["code"] == "CUSTOMER_PROFILE_PHOTO_INVALID"
    assert expect(read(owner)) == initial

    photo = BytesIO()
    Image.new("RGB", (640, 480), "yellow").save(photo, format="PNG")
    payload = {"full_name": " Cliente Actualizado ", "phone": "+1 (809) 555-0123", "city": " Santo Domingo "}
    saved = expect(save({**payload, "photo": b64encode(photo.getvalue()).decode("ascii")}))
    assert saved["full_name"] == "Cliente Actualizado" and saved["city"] == "Santo Domingo"
    with Image.open(BytesIO(b64decode(saved["photo"]))) as image:
        assert image.format == "JPEG" and image.size == (512, 384)
    assert expect(read(owner)) == saved
    assert expect(read(other)) == {"full_name": "outsider", "phone": None, "city": None, "photo": None}
    account = expect(call(client, "/me", auth=owner, method="GET"))
    assert account["full_name"] == saved["full_name"]
    assert account["phone"] == saved["phone"] == "+18095550123"
    assert all(field not in account for field in ("city", "photo"))
    assert save(payload, other).json()["code"] == "PHONE_ALREADY_USED"

    updated = expect(save({**payload, "city": "", "phone": None}))
    assert updated["city"] is None and updated["phone"] is None and updated["photo"] == saved["photo"]
    assert expect(save({**payload, "photo": None}))["photo"] is None
