from base64 import b64decode, b64encode
from datetime import datetime, timedelta
from io import BytesIO
from uuid import uuid4

from PIL import Image
from sqlalchemy import select

from app.core.config import get_settings
from app.core.security import now
from app.modules.auth.models.authentication import AuthAuditEvent
from app.modules.inspections.models.care import InspectionFindingProgress
from app.modules.workshops.models.workshop import WorkshopRequest, WorkshopWatch
from app.modules.workshops.routers import admin
from app.modules.workshops.services import directory
from tests.integration import test_report_care as care_test, workshop_desk  # noqa: F401
from tests.integration.test_authentication import call
from tests.integration.test_catalog_pricing import expect

pytestmark = care_test.pytestmark
runtime = care_test.runtime
marketplace = care_test.marketplace
company_offer = care_test.company_offer

ALL_WEEK = [{"weekday": day, "start_minute": 480, "end_minute": 1080} for day in range(7)]


def get(client, path, auth):
    return expect(call(client, path, method="GET", auth=auth))


def workshop(place, number=1, **extra):
    return {"name": f"Taller {number}", "tax_id": f"1310000{number:02d}", "phone": f"+1809555{number:04d}",
            "sector": "Evaristo Morales", "address": "Av. 27 de Febrero 212", "city": "Santo Domingo",
            "latitude": place["latitude"] + 0.005 * number, "longitude": place["longitude"], "hours": ALL_WEEK,
            "repairs": ["brakes"], "services": ["Frenos", "Tren delantero"], "warranty_months": 6, **extra}


def picture():
    file = BytesIO()
    Image.new("RGB", (40, 30), "#335577").save(file, "PNG")
    return b64encode(file.getvalue()).decode()


ANSWER = {"lines": [{"label": "Amortiguadores delanteros", "detail": "Par, originales", "amount_minor": 1_120_000},
                    {"label": "Mano de obra", "amount_minor": 260_000}],
          "original_parts": True, "work_days": 1, "pickup": True, "warranty_months": 6, "message": "Pieza en el local"}


def setup(company_offer, monkeypatch):
    monkeypatch.setattr(get_settings(), "workshop_quotes_enabled", True)
    client, run, actor, path, delivered = care_test.delivered_inspection(company_offer, monkeypatch)
    place = get(client, path + "/workshops", actor["customer"])
    made = [expect(call(client, "/test-desk/workshops", workshop(place, number), auth=actor["admin"]), 201) for number in (1, 2)]
    return client, run, actor, path, delivered, place, made


def admin_quotes(client, actor):
    return {item["workshop_name"]: item for item in get(client, "/admin/workshop-quotes", actor["admin"])}


def test_repair_from_finding_to_rating(company_offer, monkeypatch):
    client, run, actor, path, delivered, place, (near, far) = setup(company_offer, monkeypatch)
    customer, admin = actor["customer"], actor["admin"]
    assert place["workshops"] == [] and [item["key"] for item in place["findings"]] == ["brakes"]
    listing = get(client, path + "/workshops", customer)
    assert [item["id"] for item in listing["workshops"]] == [near["id"], far["id"]]
    assert 400 < listing["workshops"][0]["distance_meters"] < 700
    assert "tax_id" not in listing["workshops"][0] and "phone" not in listing["workshops"][0]
    assert call(client, path + "/workshops", method="GET", auth=actor["outsider"]).status_code == 404
    page = get(client, f"{path}/workshops/{near['id']}", customer)
    assert page["matches"] == [{"key": "brakes", "label": "Frenos", "note": "Pastillas delanteras al 30 %", "jobs": 0}]
    assert page["reviews"] == [] and page["rating"] is None

    body = {"findings": ["brakes"], "workshop_ids": [near["id"], far["id"]], "timing": "asap", "note": "Suena al frenar"}
    requests = path + "/workshop-requests"
    assert call(client, requests, {**body, "findings": ["lights"]}, auth=customer).json()["code"] == "WORKSHOP_FINDING_RESOLVED"
    assert call(client, requests, {**body, "workshop_ids": [str(uuid4())]}, auth=customer).status_code == 404
    assert call(client, requests, body, auth=actor["outsider"]).status_code == 404
    sent = expect(call(client, requests, body, auth=customer), 201)
    assert call(client, requests, body, auth=customer).json()["code"] == "WORKSHOP_REQUEST_ACTIVE"
    own = f"/workshop-requests/{sent['id']}"
    assert get(client, path + "/workshops", customer)["findings"][0]["request_id"] == sent["id"]
    assert call(client, own, method="GET", auth=actor["outsider"]).status_code == 404

    quotes = admin_quotes(client, actor)
    first, second = quotes["Taller 1"], quotes["Taller 2"]
    assert first["customer_name"] is None and first["customer_phone"] is None
    assert call(client, f"/test-desk/quotes/{first['id']}", ANSWER, method="PUT", auth=customer).status_code == 403
    assert call(client, f"/test-desk/quotes/{first['id']}", {"lines": []}, method="PUT", auth=admin).status_code == 422
    expect(call(client, f"/test-desk/quotes/{second['id']}/seen", auth=admin))
    expect(call(client, f"/test-desk/quotes/{first['id']}", ANSWER, method="PUT", auth=admin))
    seen = get(client, own, customer)
    assert [item["status"] for item in seen["quotes"]] == ["quoted", "seen"]
    assert seen["quotes"][0]["total_minor"] == 1_380_000 and seen["quotes"][0]["expired"] is False
    plan = get(client, path + "/care-plan", customer)["items"][0]
    assert plan["request"] == {"id": sent["id"], "status": "open", "quotes": 1, "can_finish": False}

    question = expect(call(client, f"/workshop-quotes/{first['id']}/messages", {"body": "¿Incluye alineación?"}, auth=customer), 201)
    assert question["from_customer"] is True
    expect(call(client, f"/test-desk/quotes/{first['id']}/messages", {"body": "Sí"}, auth=admin), 201)
    assert [item["body"] for item in get(client, f"/workshop-quotes/{first['id']}/messages", customer)] == ["¿Incluye alineación?", "Sí"]
    assert call(client, f"/workshop-quotes/{first['id']}/messages", method="GET", auth=actor["outsider"]).status_code == 404

    talk, desk = f"/workshop-quotes/{first['id']}/messages", f"/test-desk/quotes/{first['id']}/messages"
    watch = f"/admin/workshop-quotes/{first['id']}/messages"
    assert not question["read"] and not question["has_photo"]
    assert [item["read"] for item in admin_quotes(client, actor)["Taller 1"]["messages"]] == [False, True]
    shown = expect(call(client, talk, {"photo": picture()}, auth=customer), 201)
    assert shown["has_photo"] and shown["body"] == "Foto"
    assert call(client, desk + "/read", {"message_id": question["id"]}, auth=admin).status_code == 204
    assert [item["read"] for item in get(client, talk, customer) if item["from_customer"]] == [True, False]
    for _ in range(2):
        assert call(client, desk + "/read", {"message_id": shown["id"]}, auth=admin).status_code == 204
        # Going back to an older message does not undo it.
        assert call(client, desk + "/read", {"message_id": question["id"]}, auth=admin).status_code == 204
    assert all(item["read"] for item in get(client, talk, customer))
    expect(call(client, desk, {"body": "Así quedó", "photo": picture()}, auth=admin), 201)
    reply = get(client, talk, customer)[-1]
    assert reply["has_photo"] and reply["body"] == "Así quedó"
    for path_, reader in ((f"{talk}/{shown['id']}/photo", customer), (f"{talk}/{reply['id']}/photo", customer), (f"{watch}/{shown['id']}/photo", admin)):
        image = Image.open(BytesIO(b64decode(get(client, path_, reader)["photo"])))
        assert image.format == "JPEG" and image.size == (40, 30)
    assert call(client, f"{talk}/{shown['id']}/photo", method="GET", auth=actor["outsider"]).status_code == 404
    assert call(client, f"{watch}/{shown['id']}/photo", method="GET", auth=customer).status_code == 403
    assert call(client, f"/workshop-quotes/{second['id']}/messages/{shown['id']}/photo", method="GET", auth=customer).status_code == 404
    assert call(client, f"{talk}/{question['id']}/photo", method="GET", auth=customer).json()["code"] == "MESSAGE_PHOTO_NOT_FOUND"
    assert call(client, talk, {"body": " "}, auth=customer).status_code == 422
    assert call(client, talk, {"photo": "bm8="}, auth=customer).json()["code"] == "MESSAGE_PHOTO_INVALID"

    assert call(client, f"{own}/visit-days?quote_id={second['id']}", method="GET", auth=customer).json()["code"] == "WORKSHOP_QUOTE_EXPIRED"
    days = get(client, f"{own}/visit-days?quote_id={first['id']}", customer)
    assert len(days) == 5 and len(days[0]["times"]) == 6
    visit = {"quote_id": first["id"], "starts_at": days[0]["times"][1]}
    odd = (datetime.fromisoformat(visit["starts_at"]) + timedelta(minutes=7)).isoformat()
    assert call(client, own + "/visit", {**visit, "starts_at": odd}, method="PUT", auth=customer).json()["code"] == "WORKSHOP_TIME_UNAVAILABLE"
    booked = expect(call(client, own + "/visit", visit, method="PUT", auth=customer))
    assert booked["status"] == "booked" and booked["visit"]["phone"] == near["phone"] and booked["visit"]["can_change"]
    moved = expect(call(client, own + "/visit", {**visit, "starts_at": days[1]["times"][0]}, method="PUT", auth=customer))
    assert moved["visit"]["starts_at"] != booked["visit"]["starts_at"]
    chosen = admin_quotes(client, actor)
    assert chosen["Taller 1"]["customer_name"] and chosen["Taller 2"]["customer_name"] is None
    assert call(client, f"/test-desk/quotes/{first['id']}", ANSWER, method="PUT", auth=admin).json()["code"] == "WORKSHOP_REQUEST_CLOSED"
    assert call(client, own + "/finish", {"stars": 5}, auth=customer).json()["code"] == "WORKSHOP_VISIT_PENDING"

    expect(call(client, f"/test-desk/quotes/{first['id']}/progress", {"step": "ready"}, auth=admin))
    assert call(client, own + "/visit", method="DELETE", auth=customer).json()["code"] == "WORKSHOP_VISIT_STARTED"
    done = expect(call(client, own + "/finish", {"stars": 5, "comment": "Muy claro"}, auth=customer))
    assert done["status"] == "done" and done["visit"]["warranty_until"]
    assert run(lambda db: db.scalar(select(InspectionFindingProgress.resolved_at))) is not None
    assert get(client, path + "/care-plan", customer)["items"][0]["request"]["status"] == "done"
    claim = {"body": "Volvió a sonar"}
    assert expect(call(client, f"/workshop-quotes/{first['id']}/messages", claim, auth=customer), 201)["from_customer"]
    assert call(client, f"/workshop-quotes/{second['id']}/messages", claim, auth=customer).status_code == 409
    page = get(client, f"{path}/workshops/{near['id']}", customer)
    assert page["rating"] == 5 and page["stars"]["5"] == 1 and page["reviews"][0]["comment"] == "Muy claro"
    assert directory.first_name("Joel Batista Mena") == "Joel B."


def test_visit_can_be_cancelled_and_request_closes_with_the_finding(company_offer, monkeypatch):
    client, run, actor, path, _, _, (near, _) = setup(company_offer, monkeypatch)
    customer, admin = actor["customer"], actor["admin"]
    body = {"findings": ["brakes"], "workshop_ids": [near["id"]], "timing": "compare"}
    sent = expect(call(client, path + "/workshop-requests", body, auth=customer), 201)
    own, quote = f"/workshop-requests/{sent['id']}", sent["quotes"][0]["id"]
    expect(call(client, f"/test-desk/quotes/{quote}", {**ANSWER, "valid_days": 1}, method="PUT", auth=admin))
    day = get(client, f"{own}/visit-days?quote_id={quote}", customer)[0]["times"][0]
    expect(call(client, own + "/visit", {"quote_id": quote, "starts_at": day}, method="PUT", auth=customer))
    back = expect(call(client, own + "/visit", method="DELETE", auth=customer))
    assert back["status"] == "open" and back["visit"] is None and back["quotes"][0]["status"] == "quoted"
    assert admin_quotes(client, actor)["Taller 1"]["customer_name"] is None
    expect(call(client, path + "/care-plan/findings/brakes", {"resolved": True}, method="PUT", auth=customer))
    assert run(lambda db: db.scalar(select(WorkshopRequest.status))) == "cancelled"
    assert call(client, f"/workshop-quotes/{quote}/messages", {"body": "Hola"}, auth=customer).json()["code"] == "WORKSHOP_REQUEST_CLOSED"
    expect(call(client, path + "/care-plan/findings/brakes", {"resolved": False}, method="PUT", auth=customer))
    again = expect(call(client, path + "/workshop-requests", body, auth=customer), 201)
    assert expect(call(client, f"/workshop-requests/{again['id']}/cancel", auth=customer))["status"] == "cancelled"


def test_platform_publishes_workshops_and_tells_who_waits(company_offer, monkeypatch):
    client, run, actor, path, _ = care_test.delivered_inspection(company_offer, monkeypatch)
    customer, admin = actor["customer"], actor["admin"]
    place = get(client, path + "/workshops", customer)
    here = {key: place[key] for key in ("latitude", "longitude")}
    assert call(client, path + "/workshop-watch", here, method="PUT", auth=customer).status_code == 204
    assert get(client, path + "/workshops", customer)["watching"] is True
    data = workshop(place, closed_on=[now().date().isoformat()])
    assert call(client, "/test-desk/workshops", data, auth=customer).status_code == 403
    assert call(client, "/test-desk/workshops", {**data, "phone": "809"}, auth=admin).status_code == 422
    distant = {**workshop(place, 9), "latitude": place["latitude"] + 1}
    expect(call(client, "/test-desk/workshops", distant, auth=admin), 201)
    assert run(lambda db: db.scalar(select(WorkshopWatch.user_id))) is not None
    made = expect(call(client, "/test-desk/workshops", data, auth=admin), 201)
    assert run(lambda db: db.scalar(select(WorkshopWatch.user_id))) is None
    assert call(client, "/test-desk/workshops", data, auth=admin).json()["code"] == "WORKSHOP_ALREADY_EXISTS"
    one = f"/admin/workshops/{made['id']}"
    logo = expect(call(client, f"/test-desk/workshops/{made['id']}/images", {"kind": "logo", "data": picture()}, auth=admin), 201)
    response = call(client, logo["url"], method="GET")
    assert response.status_code == 200 and response.headers["content-type"] == "image/jpeg"
    assert [item["name"] for item in get(client, path + "/workshops", customer)["workshops"]] == ["Taller 1"]
    far = f"?latitude={place['latitude'] + 1}&longitude={place['longitude']}"
    assert [item["name"] for item in get(client, path + "/workshops" + far, customer)["workshops"]] == ["Taller 9"]
    assert call(client, path + "/workshops?latitude=1", method="GET", auth=customer).status_code == 422
    assert call(client, one + "/status", {"active": False}, method="PUT", auth=admin).status_code == 422
    assert call(client, one + "/status", {"active": False, "reason": "Quejas"}, method="PUT", auth=customer).status_code == 403
    for _ in range(2):
        assert expect(call(client, one + "/status", {"active": False, "reason": "Quejas"}, method="PUT", auth=admin))["active"] is False
    assert get(client, path + "/workshops", customer)["workshops"] == []
    assert call(client, f"{path}/workshops/{made['id']}", method="GET", auth=customer).status_code == 404
    assert call(client, path + "/workshop-watch", here, method="PUT", auth=customer).status_code == 204
    assert expect(call(client, one + "/status", {"active": True}, method="PUT", auth=admin))["active"] is True
    assert run(lambda db: db.scalar(select(WorkshopWatch.user_id))) is None
    events = run(lambda db: db.execute(select(AuthAuditEvent.action, AuthAuditEvent.reason).where(
        AuthAuditEvent.action.in_(("workshop_hidden", "workshop_shown"))).order_by(AuthAuditEvent.occurred_at)))
    assert [tuple(row) for row in events] == [("workshop_hidden", "Quejas"), ("workshop_shown", None)]
    assert call(client, f"/admin/workshops/{uuid4()}/status", {"active": True}, method="PUT", auth=admin).status_code == 404


def test_paused_quotes_leave_the_phone(company_offer, monkeypatch):
    client, run, actor, path, _, _, (near, _) = setup(company_offer, monkeypatch)
    customer = actor["customer"]
    assert get(client, path + "/workshops", customer)["accepts_quotes"] is True
    monkeypatch.setattr(get_settings(), "workshop_quotes_enabled", False)
    body = {"findings": ["brakes"], "workshop_ids": [near["id"]], "timing": "asap"}
    answer = call(client, path + "/workshop-requests", body, auth=customer)
    assert answer.status_code == 409 and answer.json()["code"] == "WORKSHOP_QUOTES_PAUSED"
    assert run(lambda db: db.scalar(select(WorkshopRequest.id))) is None
    listing = get(client, path + "/workshops", customer)
    assert listing["accepts_quotes"] is False and len(listing["workshops"]) == 2
    page = get(client, f"{path}/workshops/{near['id']}", customer)
    assert page["accepts_quotes"] is False and page["phone"] == near["phone"]


def test_administrators_only_watch_the_workshops():
    writes = {(method, route.path) for route in admin.router.routes for method in route.methods - {"GET", "HEAD"}}
    assert writes == {("PUT", "/admin/workshops/{workshop_id}/status")}
