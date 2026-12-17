from base64 import b64decode, b64encode
from io import BytesIO
from uuid import UUID

from PIL import Image
from sqlalchemy import select

from app.modules.evaluators.models.evaluator import EvaluatorIdentityDocument
from app.modules.users.models.user import User
from tests.integration.test_authentication import PASSWORD, call, login, verified
from tests.integration.test_catalog_pricing import expect, marketplace, pytestmark, runtime


def test_registration_reserves_the_normalized_phone(runtime):
    client, run, messages = runtime
    phone = "+1 (809) 234-5678"
    verified(client, messages, "phone-owner@example.com", phone=phone)
    auth = login(client, "phone-owner@example.com")["access_token"]
    assert expect(call(client, "/me", auth=auth, method="GET"))["phone"] == "+18092345678"
    assert expect(call(client, "/customer/profile", auth=auth, method="GET"))["phone"] == "+18092345678"
    payload = {"email": "phone-conflict@example.com", "full_name": "Otra persona", "account_type": "customer",
               "password1": PASSWORD, "password2": PASSWORD, "phone": "809-234-5678"}
    assert expect(call(client, "/auth/register", payload), 409)["code"] == "PHONE_ALREADY_USED"
    assert call(client, "/auth/register", {key: value for key, value in payload.items() if key != "phone"}).status_code == 422
    assert run(lambda db: db.scalar(select(User.id).where(User.email == payload["email"]))) is None


def test_signup_evaluator_waits_for_documents_and_admin_approval(runtime, marketplace):
    client, run, messages = runtime
    actors = marketplace[3]
    email = "new-evaluator@example.com"
    verified(client, messages, email, account_type="evaluator", phone="+18092345678")
    evaluator = login(client, email)["access_token"]
    admin = actors["admin"]
    pending = expect(call(client, "/me", auth=evaluator, method="GET"))
    assert pending["roles"] == [{"role": "EVALUATOR", "status": "pending"}]
    assert pending["evaluator_verification_required"] is True
    path = "/me/evaluator-verification"
    review = f"/admin/evaluators/{pending['id']}"

    assert call(client, "/me/availability", auth=evaluator, method="GET").status_code == 403
    assert call(client, "/me/customer-profile", auth=evaluator).status_code == 403
    assert expect(call(client, path, auth=evaluator, method="GET"))["documents"] == []
    assert call(client, path, auth=actors["customer"], method="GET").status_code == 404
    assert call(client, review + "/status", {"status": "approved"}, auth=admin, method="PATCH").status_code == 409
    assert call(client, path + "/submit", auth=evaluator).status_code == 409
    assert call(client, path + "/documents/id_front", {"image": "invalid"}, auth=evaluator, method="PUT").status_code == 422

    photo = BytesIO()
    Image.new("RGB", (256, 160), "yellow").save(photo, format="PNG")
    image = b64encode(photo.getvalue()).decode("ascii")
    for kind in ("id_front", "id_back", "driver_license", "selfie"):
        response = call(client, path + "/documents/" + kind, {"image": image}, auth=evaluator, method="PUT")
        assert kind in expect(response)["documents"]
    document = run(lambda db: db.get(EvaluatorIdentityDocument, (UUID(pending["id"]), "id_front")))
    assert document.encrypted_image.startswith(b"gAAAA") and image.encode() not in document.encrypted_image
    assert call(client, review + "/verification", auth=admin, method="GET").status_code == 404

    submitted = expect(call(client, path + "/submit", auth=evaluator))
    assert submitted["submitted_at"] is not None
    assert expect(call(client, path + "/submit", auth=evaluator)) == submitted
    assert call(client, path + "/documents/selfie", {"image": image}, auth=evaluator, method="PUT").status_code == 409
    assert call(client, review + "/verification/documents/selfie", auth=evaluator, method="GET").status_code == 403
    document_response = call(client, review + "/verification/documents/selfie", auth=admin, method="GET")
    assert document_response.headers["cache-control"] == "private, no-store"
    assert b64decode(expect(document_response)["image"]).startswith(b"\xff\xd8")
    queue = expect(call(client, "/admin/directory/users?verification_queue=true", auth=admin, method="GET"))
    assert [item["id"] for item in queue["items"]] == [pending["id"]]

    assert expect(call(client, review + "/status", {"status": "rejected"}, auth=admin, method="PATCH"))["status"] == "rejected"
    assert call(client, review + "/verification/documents/selfie", auth=admin, method="GET").status_code == 404
    expect(call(client, path + "/documents/selfie", {"image": image}, auth=evaluator, method="PUT"))
    assert expect(call(client, path + "/submit", auth=evaluator))["status"] == "pending"
    assert expect(call(client, review + "/status", {"status": "approved"}, auth=admin, method="PATCH"))["status"] == "approved"
    approved = expect(call(client, "/me", auth=evaluator, method="GET"))
    assert approved["roles"] == [{"role": "EVALUATOR", "status": "active"}]
    assert approved["evaluator_status"] == "approved"
    assert call(client, "/me/availability", auth=evaluator, method="GET").status_code == 200
