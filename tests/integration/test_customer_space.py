from base64 import b64encode
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.modules.auth.models.authentication import EmailOutbox
from app.modules.notifications.models.push import PushDelivery, PushDevice
from app.modules.notifications.services.push import enqueue_push
from app.modules.users.models.user import User
from tests.integration import test_platform_management as management
from tests.integration import test_workshops as workshops
from tests.integration.test_authentication import call
from tests.integration.test_catalog_pricing import expect

pytestmark = management.pytestmark
runtime = management.runtime
marketplace = management.marketplace
dispatch_market = management.dispatch_market
live_home_market = management.live_home_market
company_offer = management.company_offer
assigned_visit = management.assigned_visit
PDF = b64encode(b"%PDF-1.4 factura").decode()


def get(client, path, auth):
    return expect(call(client, path, method="GET", auth=auth))


@pytest.fixture
def paid(assigned_visit):
    client, run, actors, slot, reviewers = assigned_visit
    checkout, booking_id, evaluator = management.accept(client, actors, slot, reviewers)
    return client, run, actors, slot, checkout, booking_id, evaluator


def test_conversations_with_evaluators_and_workshops(paid):
    client, run, actors, slot, checkout, booking, evaluator = paid
    customer = actors["customer"]
    [empty] = get(client, "/me/conversations", customer)
    assert empty["id"] == booking and empty["open"] and empty["last_body"] is None and empty["unread"] == 0
    expect(call(client, f"/bookings/{booking}/messages", {"body": "Voy saliendo"}, auth=evaluator), 201)
    [chat] = get(client, "/me/conversations", customer)
    assert chat["last_body"] == "Voy saliendo" and not chat["last_mine"] and chat["unread"] == 1 and chat["kind"] == "evaluator"
    assert get(client, "/me/conversations", actors["outsider"]) == []
    management.finished(client, run, slot, checkout["id"], booking, "Bien")
    assert not get(client, "/me/conversations", customer)[0]["open"]


def test_workshop_conversation_is_read_when_opened(company_offer, monkeypatch):
    client, run, actor, path, delivered, place, (near, far) = workshops.setup(company_offer, monkeypatch)
    customer = actor["customer"]
    sent = expect(call(client, path + "/workshop-requests", {"findings": ["brakes"], "workshop_ids": [near["id"]], "timing": "asap"}, auth=customer), 201)
    quote = workshops.admin_quotes(client, actor)["Taller 1"]["id"]
    assert all(item["kind"] != "workshop" for item in get(client, "/me/conversations", customer))
    expect(call(client, f"/test-desk/quotes/{quote}/messages", {"body": "Hola"}, auth=actor["admin"]), 201)

    def chat():
        return next(item for item in get(client, "/me/conversations", customer) if item["kind"] == "workshop")
    assert chat()["unread"] == 1 and chat()["request_id"] == sent["id"] and chat()["open"] and chat()["subject"] == "Frenos"
    get(client, f"/workshop-quotes/{quote}/messages", customer)
    assert chat()["unread"] == 0
    expect(call(client, f"/test-desk/quotes/{quote}/messages", {"body": "¿Sigue ahí?"}, auth=actor["admin"]), 201)
    assert chat()["unread"] == 1

    assert call(client, f"/me/favorites/workshops/{uuid4()}", method="PUT", auth=customer).status_code == 404
    assert call(client, f"/me/favorites/workshops/{near['id']}", method="PUT", auth=customer).status_code == 204
    [shop] = get(client, "/me/favorites", customer)
    assert shop["kind"] == "workshop" and shop["report_booking_id"] == delivered["booking_id"] and shop["times"] == 0


def test_alert_choices_decide_what_reaches_the_phone(paid, monkeypatch):
    client, run, actors, *_ = paid
    customer = actors["customer"]
    monkeypatch.setenv("EXPO_PUSH_ENABLED", "true")
    get_settings.cache_clear()
    path = "/me/alert-choices"
    assert get(client, path, customer) == {"muted": [], "email_reports": False}
    assert call(client, path, {"muted": ["payments"]}, method="PUT", auth=customer).status_code == 422
    user = UUID(get(client, "/me", customer)["id"])
    assert call(client, f"/me/push-devices/{uuid4()}", {"token": "ExpoPushToken[space]"}, method="PUT", auth=customer).status_code == 204

    async def with_card(db):
        (await db.scalar(select(PushDevice))).journey_card = True
        (await db.scalar(select(PushDevice))).card_version = 2
    run(with_card)

    def arrives(kind):
        target = uuid4()

        async def send(db):
            await enqueue_push(db, {user}, kind, target, moment="en_route" if kind == "journey" else None)
            await db.flush()
            return await db.scalar(select(PushDelivery.kind).where(PushDelivery.target_id == target)) is not None
        return run(send)

    assert arrives("journey") and arrives("customer_message") and not arrives("booking_cancelled")
    expect(call(client, path, {"muted": ["trip", "messages"]}, method="PUT", auth=customer))
    assert not any(arrives(kind) for kind in ("journey", "arrival", "visit_reminder", "customer_message"))
    # The card is gone, so what it used to show arrives as a notice; what cannot be turned off still does.
    assert all(arrives(kind) for kind in ("booking_cancelled", "report", "live_booking", "scheduled_payment_due"))


def test_help_cases_join_appointments_and_general_questions(paid, monkeypatch):
    client, run, actors, slot, checkout, booking, _ = paid
    customer, admin, outsider = actors["customer"], actors["admin"], actors["outsider"]
    body = {"id": str(uuid4()), "category": "other", "description": "¿Puedo cambiar mi correo?", "photos": [workshops.picture()]}
    first = expect(call(client, "/me/help-cases", body, auth=customer), 201)
    assert first["photos"] == 1 and first["booking_id"] is None
    assert expect(call(client, "/me/help-cases", body, auth=customer), 201)["id"] == first["id"]
    assert call(client, "/me/help-cases", {**body, "description": "Otra pregunta distinta"}, auth=customer).status_code == 409
    assert call(client, "/me/help-cases", body, auth=outsider).status_code == 409
    about = {"id": str(uuid4()), "category": "service", "description": "El evaluador no llegó", "booking_id": booking}
    assert call(client, "/me/help-cases", about, auth=outsider).status_code == 404
    expect(call(client, "/me/help-cases", about, auth=customer), 201)
    assert [item["id"] for item in get(client, "/me/help-cases", customer)] == [about["id"], body["id"]]
    assert get(client, "/admin/booking-support-cases", admin)["total"] == 1

    assert call(client, "/admin/help-cases", method="GET", auth=customer).status_code == 403
    page = get(client, "/admin/help-cases?status=open", admin)
    assert page["total"] == 1 and page["items"][0]["photos"] == 1
    assert len(get(client, f"/admin/help-cases/{body['id']}/photos", admin)) == 1
    answer = f"/admin/help-cases/{body['id']}/response"
    expect(call(client, answer, {"response": "Sí, desde Editar perfil."}, method="PUT", auth=admin))
    assert call(client, answer, {"response": "Otra respuesta."}, method="PUT", auth=admin).status_code == 409
    assert get(client, "/me/help-cases", customer)[1]["response"] == "Sí, desde Editar perfil."


def test_favorite_and_repeat_the_last_visit(paid):
    client, run, actors, slot, checkout, booking, evaluator = paid
    customer = actors["customer"]
    provider = next(item["id"] for item in get(client, f"/providers?market_id={slot['market_id']}&limit=50", customer)
                    if item["display_name"] == get(client, "/me/conversations", customer)[0]["name"])
    history = f"/me/providers/{provider}/history"
    assert get(client, history, customer)["favorite"] is False
    for _ in range(2):
        assert call(client, f"/me/favorites/providers/{provider}", method="PUT", auth=customer).status_code == 204
    management.finished(client, run, slot, checkout["id"], booking, "Bien")
    [saved] = get(client, "/me/favorites", customer)
    assert saved["id"] == provider and saved["times"] == 1 and saved["last_at"] and saved["kind"] == "evaluator"
    about = get(client, history, customer)
    assert about["favorite"] and about["visits"][0]["booking_id"] == booking and about["visits"][0]["report"]
    assert get(client, history, actors["outsider"]) == {"favorite": False, "visits": [], "repeat": None}
    assert call(client, f"/me/favorites/providers/{uuid4()}", method="PUT", auth=customer).status_code == 404
    assert call(client, f"/me/favorites/providers/{provider}", method="DELETE", auth=customer).status_code == 204
    assert get(client, "/me/favorites", customer) == []


def test_invoice_is_asked_by_the_customer_and_issued_by_the_platform(paid):
    client, run, actors, slot, checkout, booking, _ = paid
    customer, admin = actors["customer"], actors["admin"]
    path = f"/me/activity-checkouts/{checkout['id']}/invoice"
    details = {"kind": "business", "tax_id": "1-31-24679-6", "legal_name": "Transporte Cruz SRL", "email": "facturas@example.com"}
    assert get(client, path, customer)["available"] is False
    assert call(client, path, details, auth=customer).json()["code"] == "INVOICE_UNAVAILABLE"
    management.finished(client, run, slot, checkout["id"], booking, "Bien")
    about = get(client, path, customer)
    assert about["available"] and about["amount_minor"] > about["tax_minor"] >= 0 and about["invoice"] is None
    assert call(client, path, method="GET", auth=actors["outsider"]).status_code == 404
    assert call(client, path, {**details, "tax_id": "131246795"}, auth=customer).status_code == 422
    asked = expect(call(client, path, {**details, "save": True}, auth=customer), 201)
    assert asked["status"] == "requested" and asked["tax_id"] == "131246796" and asked["number"] is None
    assert get(client, "/me/tax-profile", customer)["legal_name"] == "Transporte Cruz SRL"
    fixed = expect(call(client, path, {"kind": "person", "legal_name": "Ana Cruz", "email": "ana@example.com"}, auth=customer), 201)
    assert fixed["tax_id"] is None and fixed["legal_name"] == "Ana Cruz"
    assert call(client, path + "/pdf", method="GET", auth=customer).status_code == 404

    issue = f"/admin/invoices/{checkout['id']}"
    assert get(client, "/admin/invoices?status=requested", admin)["total"] == 1
    assert call(client, issue, {"number": "E320000000001", "pdf": PDF}, method="PUT", auth=customer).status_code == 403
    assert call(client, issue, {"number": "123", "pdf": PDF}, method="PUT", auth=admin).status_code == 422
    assert call(client, issue, {"number": "E320000000001", "pdf": b64encode(b"<html></html>").decode()}, method="PUT", auth=admin).json()["code"] == "INVOICE_PDF_INVALID"
    assert expect(call(client, issue, {"number": "E320000000001", "pdf": PDF}, method="PUT", auth=admin))["status"] == "issued"
    file = call(client, path + "/pdf", method="GET", auth=customer)
    assert file.content.startswith(b"%PDF-") and file.headers["content-type"] == "application/pdf"
    assert call(client, path, details, auth=customer).json()["code"] == "INVOICE_ISSUED"


def test_report_email_only_for_whoever_asked(company_offer, monkeypatch):
    client, run, ids, actor, *_ = company_offer
    expect(call(client, "/me/alert-choices", {"email_reports": True}, method="PUT", auth=actor["customer"]))
    workshops.care_test.delivered_inspection(company_offer, monkeypatch)

    async def sent(db):
        rows = await db.execute(select(EmailOutbox.subject, User.id).join(User, User.email == EmailOutbox.recipient))
        return [user for subject, user in rows if subject == "Tu informe está listo"]
    assert run(sent) == [UUID(get(client, "/me", actor["customer"])["id"])]


def test_legal_texts_can_be_read_inside_the_app(assigned_visit):
    client, _, actors, *_ = assigned_visit
    links = {"terms_url": "https://example.com/t", "privacy_url": "https://example.com/p"}
    texts = [{"title": "Quiénes somos", "body": "Chequeao conecta clientes y evaluadores."}]
    expect(call(client, "/admin/legal-publications", {"version": "1", **links}, auth=actors["admin"]), 201)
    assert get(client, "/auth/legal", None)["publication"]["terms_sections"] is None
    expect(call(client, "/admin/legal-publications", {"version": "2", **links, "terms_sections": texts}, auth=actors["admin"]), 201)
    publication = get(client, "/auth/legal", None)["publication"]
    assert publication["terms_sections"] == texts and publication["privacy_sections"] is None
