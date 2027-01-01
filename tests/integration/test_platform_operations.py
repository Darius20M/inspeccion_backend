from base64 import b64encode
from datetime import timedelta
from io import BytesIO
from urllib.parse import urlencode
from uuid import UUID, uuid4

import pytest
from PIL import Image
from sqlalchemy import select

from app.core.config import get_settings
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.support_case import BookingSupportCase
from app.modules.companies.models.company import Company
from app.modules.ledger.models.entry import PaymentEntry
from app.modules.payments.models.payment import Payment
from app.modules.platform.search import read
from tests.integration import test_checkout as checkout_tests
from tests.integration.test_authentication import call, login, verified
from tests.integration.test_catalog_pricing import expect
from tests.integration.test_checkout import confirm, inbox, publish

pytestmark = checkout_tests.pytestmark
runtime = checkout_tests.runtime
marketplace = checkout_tests.marketplace
dispatch_market = checkout_tests.dispatch_market
live_home_market = checkout_tests.live_home_market


def get(client, path, auth, **params):
    return expect(call(client, path + (f"?{urlencode(params, doseq=True)}" if params else ""), method="GET", auth=auth))


@pytest.fixture
def charged(live_home_market, monkeypatch):
    """A customer cancelled an assigned job after the grace period and paid the fee."""
    client, run, actors, slot, reviewers = live_home_market
    monkeypatch.setenv("CANCELLATION_FEES_TEST_ENABLED", "true")
    get_settings.cache_clear()
    publish(client, actors, slot, "home", cancellation={"cap_minor": 60_000})
    customer = actors["customer"]
    name, evaluator = next(iter(reviewers.items()))
    expect(call(client, "/evaluator/search/start", checkout_tests.LOCATION, auth=evaluator))
    quote = expect(call(client, "/checkout-quotes", {
        **slot, "starts_at": None, "modality": "home", "channel": "automatic", "timing": "now",
        "location": {"latitude": 18.492645, "longitude": -69.931728}, "vehicle_description": "Toyota Corolla 2015"}, auth=customer), 201)
    consent = f"/checkout-quotes/{quote['id']}/cancellation-acceptance"
    assert call(client, consent, {"policy_id": quote["cancellation_policy_id"]}, method="PUT", auth=customer).status_code == 204
    expect(confirm(client, quote["id"], customer), 201)
    state = expect(call(client, "/evaluator/search", method="GET", auth=evaluator))
    offer = inbox(client, reviewers)[name]
    booking_id = expect(call(client, f"/evaluator/requests/{offer['id']}/accept",
                             {"search_id": state["search_id"]}, auth=evaluator))["booking_id"]

    async def end_grace(db):
        (await db.get_one(Booking, UUID(booking_id))).confirmed_at -= timedelta(minutes=6)
    run(end_grace)
    path = f"/bookings/{booking_id}"
    fee = expect(call(client, path + "/cancellation-preview", method="GET", auth=customer))["fee_minor"]
    assert fee > 0
    assert expect(call(client, path + "/cancel-live", {"accepted_fee_minor": fee, "reason": "Ya no lo necesito"},
                       auth=customer))["status"] == "cancelled"
    return client, run, actors, quote["id"], booking_id, fee


@pytest.mark.parametrize("keep", [True, False])
def test_admin_decides_a_cancellation_charge_from_the_queue(charged, keep):
    client, run, actors, checkout_id, booking_id, fee = charged
    admin, customer = actors["admin"], actors["customer"]
    queue = "/admin/control/cancellations"
    assert call(client, queue, method="GET", auth=customer).status_code == 403
    page = get(client, queue, admin)
    [item] = page["items"]
    assert page["total"] == 1 and item["checkout_id"] == checkout_id and item["booking_id"] == booking_id
    assert item["vehicle"] == "Toyota Corolla 2015" and item["cancellation_reason"] == "Ya no lo necesito"
    assert item["charge"]["fee_minor"] == fee and item["charge"]["stage"] == "assigned"
    assert item["charge"]["waivable"] and item["charge"]["decision"] is None
    assert get(client, queue, admin, by="provider") == {"total": 0, "items": []}
    work = get(client, "/admin/control/inbox", admin)
    assert work["oldest"] and work["counts"]["charges"] == 1 and work["charges"][0]["checkout_id"] == checkout_id

    keep_path = f"/admin/checkouts/{checkout_id}/cancellation-fee-kept"
    waive_path = f"/admin/checkouts/{checkout_id}/cancellation-waiver"
    assert call(client, keep_path, auth=customer).status_code == 403
    for _ in range(2):
        response = call(client, keep_path, auth=admin) if keep else call(client, waive_path, {"reason": "Llegó tarde"}, auth=admin)
        assert response.status_code == 204, response.text
    if not keep:
        assert call(client, keep_path, auth=admin).json()["code"] == "CANCELLATION_ALREADY_DECIDED"
    assert get(client, queue, admin)["total"] == 0
    decided = get(client, f"/admin/control/bookings/{booking_id}", admin)
    assert decided["charge"]["decision"] == ("kept" if keep else "waived")

    async def money(db):
        return ((await db.get_one(Payment, UUID(checkout_id))).status,
                await db.get(PaymentEntry, (UUID(checkout_id), "refund")) is not None)
    assert run(money) == (("captured", False) if keep else ("refunded", True))


def test_search_understands_names_vehicles_and_plain_phrases(charged):
    client, run, actors, _, booking_id, _ = charged
    admin = actors["admin"]

    def find(text):
        return get(client, "/admin/control/search", admin, q=text)

    assert call(client, "/admin/control/search?q=corolla", method="GET", auth=actors["customer"]).status_code == 403
    assert find("") == {"people": [], "bookings": [], "cases": [], "companies": []}
    assert [row["booking_id"] for row in find("córolla")["bookings"]] == [booking_id]
    customer = get(client, "/me", actors["customer"])
    assert customer["id"] in [row["id"] for row in find(customer["email"])["people"]]
    assert [row["booking_id"] for row in find("canceladas hoy")["bookings"]] == [booking_id]
    assert find("canceladas ayer")["bookings"] == [] and find("citas canceladas corolla")["bookings"]
    assert find("cancelada %")["bookings"] == find("canceladas")["bookings"]

    case_id = str(uuid4())
    expect(call(client, f"/bookings/{booking_id}/support-cases", {
        "id": case_id, "category": "payment", "description": "Me cobraron dos veces la misma visita"}, auth=actors["customer"]), 201)
    assert [row["id"] for row in find("consultas sin responder")["cases"]] == [case_id]
    [case] = get(client, "/admin/booking-support-cases", admin, q="corolla")["items"]
    assert case["vehicle"] == "Toyota Corolla 2015" and case["author_name"]
    assert get(client, "/admin/booking-support-cases", admin, q="camion")["items"] == []
    work = get(client, "/admin/control/inbox", admin)
    assert work["counts"]["support"] == 1 and work["support"][0]["vehicle"] == "Toyota Corolla 2015"
    expect(call(client, f"/admin/booking-support-cases/{case_id}/response",
                {"response": "Ya devolvimos el segundo cobro."}, method="PUT", auth=admin))
    assert find("consultas sin responder")["cases"] == []

    async def opened_by_company(db):
        company = await db.scalar(select(Company))
        (await db.get_one(BookingSupportCase, UUID(case_id))).company_id = company.id
        return company.brand_name
    company = run(opened_by_company)
    [case] = get(client, "/admin/booking-support-cases", admin, q=company)["items"]
    assert case["from_company"] and case["author_name"] == company != case["customer_name"]
    assert [row["author_name"] for row in find(company)["cases"]] == [company]


def test_intents_ignore_accents_and_keep_the_words_that_matter():
    assert read("Evaluadores sin documentos") == ({"evaluators", "documents"}, [], True)
    assert read("cancelación de María Peña") == ({"cancelled"}, ["maria", "pena"], False)


def test_admin_asks_for_single_photos_again(runtime, marketplace):
    client, _, messages = runtime
    admin = marketplace[3]["admin"]
    email = "photo-evaluator@example.com"
    verified(client, messages, email, account_type="evaluator", phone="+18092349999")
    evaluator = login(client, email)["access_token"]
    user_id = get(client, "/me", evaluator)["id"]
    path, corrections = "/me/evaluator-verification", f"/admin/evaluators/{user_id}/verification/corrections"
    photo = BytesIO()
    Image.new("RGB", (256, 160), "yellow").save(photo, format="PNG")
    body = {"image": b64encode(photo.getvalue()).decode("ascii")}
    assert user_id in [row["id"] for row in get(client, "/admin/control/search", admin, q="evaluadores sin documentos")["people"]]
    assert user_id in [row["id"] for row in get(client, "/admin/directory/users", admin, q="2349999")["items"]]
    assert call(client, corrections, {"documents": {"selfie": "blurry"}}, auth=admin).status_code == 409
    expect(call(client, f"{path}/documents/id_front", body, auth=evaluator, method="PUT"))
    reminder = f"/admin/evaluators/{user_id}/verification/reminder"
    assert call(client, reminder, auth=evaluator).status_code == 403
    assert call(client, reminder, auth=admin).status_code == 204
    assert call(client, reminder, auth=admin).json()["code"] == "DOCUMENTS_ALREADY_REMINDED"
    reminded = [text for recipient, _, text in messages() if recipient == email][-1]
    assert "Foto del rostro" in reminded and "Frente de la cédula" not in reminded
    [person] = get(client, "/admin/directory/users", admin, id=user_id)["items"]
    assert person["documents"] == 1
    for kind in ("id_back", "driver_license", "selfie"):
        expect(call(client, f"{path}/documents/{kind}", body, auth=evaluator, method="PUT"))
    expect(call(client, path + "/submit", auth=evaluator))
    assert get(client, "/admin/control/inbox", admin)["counts"]["identity"] == 1

    assert call(client, corrections, {"documents": {"selfie": "blurry"}}, auth=evaluator).status_code == 403
    assert call(client, corrections, {"documents": {}}, auth=admin).status_code == 422
    assert expect(call(client, corrections, {"documents": {"selfie": "blurry"}}, auth=admin))["status"] == "rejected"
    state = get(client, path, evaluator)
    assert state["corrections"] == {"selfie": "blurry"} and len(state["documents"]) == 4
    assert "Foto del rostro: se ve borrosa." in [text for recipient, _, text in messages() if recipient == email][-1]
    # The photo that was asked for must be replaced before sending the application again.
    assert call(client, path + "/submit", auth=evaluator).status_code == 409
    assert expect(call(client, f"{path}/documents/selfie", body, auth=evaluator, method="PUT"))["corrections"] == {}
    assert expect(call(client, path + "/submit", auth=evaluator))["status"] == "pending"


def test_audit_and_catalog_filters(charged):
    client, _, actors, checkout_id, _, _ = charged
    admin = actors["admin"]
    customer = get(client, "/me", actors["customer"])
    assert call(client, f"/admin/users/{customer['id']}/status", {"active": True}, method="PATCH", auth=admin).status_code == 200
    audit = "/admin/control/audit"
    people = get(client, audit, admin, group="people", relevant=True)["items"]
    assert people[0]["action"] == "account_activated" and people[0]["target"] == customer["full_name"]
    assert "login" not in {row["action"] for row in people}
    assert "checkout_policy_published" in {row["action"] for row in get(client, audit, admin, group="settings")["items"]}
    assert get(client, audit, admin, q="nadie se llama así")["items"] == []
    found = get(client, audit, admin, q="nadie se llama así", action=["checkout_policy_published"])["items"]
    assert {row["action"] for row in found} == {"checkout_policy_published"}
    policies = get(client, "/admin/checkout-policies", admin)
    assert policies and {"market", "service", "vehicle", "modality", "currency"} <= policies[0].keys()
