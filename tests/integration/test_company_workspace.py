from base64 import b64encode
from datetime import date, datetime, timedelta
from io import BytesIO
from uuid import UUID, uuid4
from zipfile import ZipFile

import pytest
from PIL import Image
from pypdf import PdfReader
from sqlalchemy import select, update

from app.core.config import get_settings
from app.core.security import now
from app.modules.bookings.models.journey import BookingMessage
from app.modules.companies.services import alerts
from app.modules.inspections.services import inspection as inspection_service
from app.modules.notifications.models.push import PushDelivery
from app.modules.providers.models.provider import Provider
from tests.integration import test_checkout as checkout
from tests.integration.test_authentication import call
from tests.integration.test_catalog_pricing import expect
from tests.integration.test_company_bookings import quote_and_submit

pytestmark = checkout.pytestmark
runtime = checkout.runtime
marketplace = checkout.marketplace
company_offer = checkout.company_offer
simulator = checkout.simulator


def picture(mode="RGB", size=(900, 600), kind="PNG"):
    output = BytesIO()
    Image.new(mode, size, (255, 204, 40) if mode == "RGB" else (0, 0, 0, 0)).save(output, kind)
    return b64encode(output.getvalue()).decode()


def get(client, path, auth, status=200):
    return expect(call(client, path, method="GET", auth=auth), status)


def assigned(client, ids, actors, company_id, slot):
    _, request = quote_and_submit(client, slot, actors["customer"])
    booking = expect(call(client, f"/companies/{company_id}/inspection-requests/{request['id']}/assign",
                          {"evaluator_id": str(ids["team"])}, auth=actors["owner"]), 201)
    return request, booking


def deliver(client, actors, booking, slot, monkeypatch):
    expect(call(client, f"/admin/service-types/{slot['service_type_id']}/inspection-templates", {
        "title": "Prueba", "required_photos": 0, "fields": [{"key": "brakes", "label": "Frenos", "kind": "check"}]}, auth=actors["admin"]))
    monkeypatch.setattr(inspection_service, "now", lambda: datetime.fromisoformat(slot["starts_at"]) + timedelta(seconds=1))
    draft = expect(call(client, f"/bookings/{booking['id']}/inspection/start", auth=actors["team"]), 201)
    path = f"/inspections/{draft['id']}"
    expect(call(client, path, {"revision": 1, "answers": {"brakes": {"value": "pass"}}}, method="PATCH", auth=actors["team"]))
    expect(call(client, path + "/submit", {"revision": 2}, auth=actors["team"]))


def test_public_page_shows_the_customer_what_the_company_saves(company_offer):
    client, _, _, actors, company_id, local, _, _ = company_offer
    owner, root = actors["owner"], f"/companies/{company_id}"
    page = get(client, root + "/public-page", owner)
    assert page["display_name"] == "Taller" and page["logo"] is None and page["photos"] == []
    for role, status in (("team", 403), ("outsider", 404)):
        assert call(client, root + "/public-page", method="GET", auth=actors[role]).status_code == status
        assert call(client, root + "/images", {"kind": "logo", "data": picture()}, auth=actors[role]).status_code == status
    saved = expect(call(client, root + "/public-page", {"display_name": "Taller Naco", "description": "Revisamos antes de comprar."},
                        method="PUT", auth=owner))
    assert (saved["display_name"], saved["description"]) == ("Taller Naco", "Revisamos antes de comprar.")
    assert call(client, root + "/images", {"kind": "logo", "data": b64encode(b"no").decode()}, auth=owner).json()["code"] == "COMPANY_IMAGE_INVALID"
    first = expect(call(client, root + "/images", {"kind": "logo", "data": picture("RGBA")}, auth=owner), 201)
    logo = expect(call(client, root + "/images", {"kind": "logo", "data": picture()}, auth=owner), 201)
    cover = expect(call(client, root + "/images", {"kind": "cover", "data": picture(size=(3000, 1000), kind="JPEG")}, auth=owner), 201)
    photos = [expect(call(client, root + "/images", {"kind": "photo", "data": picture()}, auth=owner), 201) for _ in range(8)]
    assert call(client, root + "/images", {"kind": "photo", "data": picture()}, auth=owner).json()["code"] == "COMPANY_PHOTO_LIMIT"
    assert call(client, first["url"], method="GET").status_code == 404
    served = call(client, cover["url"], method="GET")
    assert served.headers["Content-Type"] == "image/jpeg" and Image.open(BytesIO(served.content)).width == 1600
    assert call(client, f"{root}/images/{photos[0]['id']}", method="DELETE", auth=actors["outsider"]).status_code == 404
    assert call(client, f"{root}/images/{photos[0]['id']}", method="DELETE", auth=owner).status_code == 204
    page = get(client, root + "/public-page", owner)
    assert page["logo"] == logo and page["cover"] == cover and page["photos"] == photos[1:]
    public = get(client, f"/providers/{local['provider_id']}/profile", actors["customer"])
    assert public["display_name"] == "Taller Naco" and public["bio"] == "Revisamos antes de comprar." and public["photo"]
    assert public["cover_url"] == cover["url"] and public["photo_urls"] == [photo["url"] for photo in photos[1:]]


def test_team_calendar_hours_and_days_off(company_offer):
    client, _, ids, actors, company_id, local, home, _ = company_offer
    owner, root = actors["owner"], f"/companies/{company_id}"
    person = f"{root}/evaluators/{ids['busy']}"
    request, _ = assigned(client, ids, actors, company_id, local)
    _, waiting = quote_and_submit(client, home, actors["outsider"])
    day = datetime.fromisoformat(local["starts_at"]).date()
    week = get(client, f"{root}/calendar?week={day}", owner)
    assert date.fromisoformat(week["week_start"]).weekday() == 0 and {item["id"] for item in week["evaluators"]} == {str(ids["team"]), str(ids["busy"])}
    visits = {visit["request_id"]: visit for visit in week["visits"]}
    assert visits[request["id"]]["evaluator_id"] == str(ids["team"]) and visits[request["id"]]["state"] == "scheduled"
    assert visits[waiting["id"]]["evaluator_id"] is None and visits[waiting["id"]]["state"] == "awaiting"
    for role, status in (("team", 403), ("outsider", 404)):
        assert call(client, root + "/calendar", method="GET", auth=actors[role]).status_code == status
        assert call(client, person + "/schedule", {"hours": []}, method="PUT", auth=actors[role]).status_code == status
    hours = [{"weekday": 0, "start_minute": 480, "end_minute": 720}]
    assert expect(call(client, person + "/schedule", {"hours": hours}, method="PUT", auth=owner))["hours"] == hours
    assert get(client, person + "/schedule", owner)["hours"] == hours
    assert call(client, f"{root}/evaluators/{ids['independent']}/schedule", {"hours": hours}, method="PUT", auth=owner).status_code == 404

    off = {"starts_on": str(day), "ends_on": str(day + timedelta(days=1)), "note": "Cita médica"}
    assert call(client, f"{root}/evaluators/{ids['team']}/days-off", off, auth=owner).json()["code"] == "CALENDAR_OVERLAP"
    [added] = expect(call(client, person + "/days-off", off, auth=owner), 201)["days_off"]
    assert {key: added[key] for key in off} == off and added["own"] is False
    eligible = get(client, f"{root}/inspection-requests/{waiting['id']}/eligible-evaluators", owner)
    assert str(ids["busy"]) not in {item["id"] for item in eligible}
    # What the evaluator blocks alone is seen without its reason, and only they can remove it.
    start = datetime.combine(day + timedelta(days=5), datetime.min.time(), datetime.fromisoformat(local["starts_at"]).tzinfo) + timedelta(hours=4)
    expect(call(client, "/me/calendar-blocks", {"starts_at": start.isoformat(), "ends_at": (start + timedelta(days=1)).isoformat()},
                auth=actors["busy"]), 201)
    listed = get(client, person + "/schedule", owner)["days_off"]
    [own] = [item for item in listed if item["own"]]
    assert own["note"] is None and own["starts_on"] == own["ends_on"]
    assert call(client, f"{person}/days-off/{own['id']}", method="DELETE", auth=owner).status_code == 404
    left = expect(call(client, f"{person}/days-off/{added['id']}", method="DELETE", auth=owner))["days_off"]
    assert [item["id"] for item in left] == [own["id"]]
    assert call(client, person + "/days-off", {**off, "ends_on": str(day - timedelta(days=1))}, auth=owner).status_code == 422
    past = str(day - timedelta(days=9))
    assert call(client, person + "/days-off", {"starts_on": past, "ends_on": past}, auth=owner).status_code == 422


def test_company_talks_with_its_customer(company_offer, monkeypatch):
    client, run, ids, actors, company_id, local, _, _ = company_offer
    owner, customer, root = actors["owner"], actors["customer"], f"/companies/{company_id}/conversations"
    assert get(client, root, owner) == []
    request, booking = assigned(client, ids, actors, company_id, local)
    [empty] = get(client, root, owner)
    assert empty["booking_id"] == booking["id"] and empty["last_body"] is None and empty["unread"] == 0 and empty["open"]
    own, theirs = f"{root}/{booking['id']}", f"/bookings/{booking['id']}/messages"
    asked = expect(call(client, theirs, {"body": "¿Ya vienen?"}, auth=customer), 201)
    assert asked["from_customer"] and asked["company_name"] is None
    [talk] = get(client, root, owner)
    assert talk["unread"] == 1 and talk["last_body"] == "¿Ya vienen?" and talk["request_id"] == request["id"]
    for role, status in (("team", 403), ("outsider", 404)):
        assert call(client, own + "/messages", method="GET", auth=actors[role]).status_code == status
        assert call(client, own + "/messages", {"body": "Hola"}, auth=actors[role]).status_code == status
    assert call(client, own + "/messages", {}, auth=owner).status_code == 422
    answer = expect(call(client, own + "/messages", {"body": "Va en camino"}, auth=owner), 201)
    assert answer["company_name"] == "Taller" and not answer["from_customer"]
    assert get(client, root, owner)[0]["unread"] == 0
    photo = expect(call(client, own + "/messages", {"photo": picture()}, auth=owner), 201)
    assert photo["has_photo"] and get(client, root, owner)[0]["last_photo"]
    seen = get(client, theirs, customer)
    assert [row["company_name"] for row in seen] == [None, "Taller", "Taller"] and seen[2]["has_photo"]
    assert get(client, f"{theirs}/{photo['id']}/photo", customer)["photo"]
    assert get(client, f"{own}/messages/{photo['id']}/photo", owner)["photo"]
    assert call(client, f"{theirs}/{photo['id']}/photo", method="GET", auth=actors["outsider"]).status_code == 404
    assert call(client, f"{theirs}/{answer['id']}/photo", method="GET", auth=customer).status_code == 404
    assert call(client, theirs + "/read", {"through_message_id": photo["id"]}, auth=customer).status_code == 204
    assert all(row["read_at"] for row in get(client, own + "/messages", owner)[1:])
    sent = expect(call(client, theirs, {"photo": picture()}, auth=customer), 201)
    assert sent["has_photo"] and get(client, root, owner)[0]["unread"] == 1
    assert call(client, own + "/read", auth=owner).status_code == 204
    assert get(client, root, owner)[0]["unread"] == 0
    deliver(client, actors, booking, local, monkeypatch)
    assert call(client, own + "/messages", {"body": "Tarde"}, auth=owner).json()["code"] == "BOOKING_CHAT_CLOSED"
    assert get(client, root, owner)[0]["open"] is False

    async def count(db):
        return len(list(await db.scalars(select(BookingMessage.id).where(BookingMessage.booking_id == UUID(booking["id"])))))
    assert run(count) == 4


def test_company_reports_a_problem_and_reads_the_answer(company_offer):
    client, _, ids, actors, company_id, local, _, _ = company_offer
    owner, admin = actors["owner"], actors["admin"]
    request, booking = assigned(client, ids, actors, company_id, local)
    path = f"/companies/{company_id}/inspection-requests/{request['id']}/support-cases"
    case = {"id": str(uuid4()), "category": "service", "description": "El cliente no estaba en la dirección.", "photos": [picture(), picture()]}
    assert call(client, path, case, auth=actors["team"]).status_code == 403
    assert call(client, path, case, auth=actors["outsider"]).status_code == 404
    created = expect(call(client, path, case, auth=owner), 201)
    assert expect(call(client, path, case, auth=owner), 201) == created
    assert call(client, path, {**case, "description": "Otra cosa distinta"}, auth=owner).status_code == 409
    assert get(client, path, owner) == [created]
    # The customer never sees what the company reported.
    assert get(client, f"/bookings/{booking['id']}/support-cases", actors["customer"]) == []
    [listed] = get(client, "/admin/booking-support-cases", admin)["items"]
    assert listed["from_company"] is True
    assert len(get(client, f"/admin/booking-support-cases/{case['id']}/photos", admin)) == 2
    assert call(client, f"/admin/booking-support-cases/{case['id']}/photos", method="GET", auth=owner).status_code == 403
    expect(call(client, f"/admin/booking-support-cases/{case['id']}/response", {"response": "Ya hablamos con el cliente."}, method="PUT", auth=admin))
    assert get(client, path, owner)[0]["response"] == "Ya hablamos con el cliente."
    [alert] = [item for item in get(client, f"/companies/{company_id}/alerts", owner)["alerts"] if item["kind"] == "support"]
    assert alert["text"] == "Ya hablamos con el cliente." and alert["request_id"] == request["id"]


def test_alerts_reviews_and_replies(company_offer, monkeypatch):
    client, _, ids, actors, company_id, local, home, _ = company_offer
    owner, customer, root = actors["owner"], actors["customer"], f"/companies/{company_id}"
    request, booking = assigned(client, ids, actors, company_id, local)
    _, waiting = quote_and_submit(client, home, actors["outsider"])
    deliver(client, actors, booking, local, monkeypatch)
    rating = f"/bookings/{booking['id']}/inspection-rating"
    review = {"stars": 2, "comment": "Llegaron tarde"}
    expect(call(client, rating, review, auth=customer, method="PUT"), 201)
    reply = f"{root}/reviews/{booking['id']}/reply"
    assert call(client, reply, {"reply": "Lo sentimos"}, method="PUT", auth=owner).json()["code"] == "REVIEW_NOT_PUBLIC"
    first = get(client, root + "/alerts", owner)
    [low] = [item for item in first["alerts"] if item["kind"] == "review"]
    assert low["text"] is None and low["stars"] == 2 and not low["replied"]
    expect(call(client, rating, {**review, "publish_comment": True}, auth=customer, method="PUT"))
    for role, status in (("team", 403), ("outsider", 404)):
        assert call(client, reply, {"reply": "Lo sentimos"}, method="PUT", auth=actors[role]).status_code == status
        assert call(client, root + "/alerts", method="GET", auth=actors[role]).status_code == status
    for words in ("Lo sentimos", "Lo sentimos, ya hablamos con el equipo."):
        assert call(client, reply, {"reply": words}, method="PUT", auth=owner).status_code == 204
    assert get(client, root + "/reviews", owner)["reviews"][0]["reply"] == words
    [public] = get(client, f"/providers/{local['provider_id']}/profile", customer)["recent_reviews"]
    assert public["reply"] == words

    current = get(client, root + "/alerts", owner)
    kinds = {item["kind"]: item for item in current["alerts"]}
    assert set(kinds) == {"request", "report", "review"} and kinds["review"]["replied"] and kinds["review"]["text"] == "Llegaron tarde"
    assert kinds["request"]["request_id"] == waiting["id"] and current["unread"] >= 2
    settings = {"muted": ["review", "message"], "daily_email": True}
    assert expect(call(client, root + "/alert-settings", settings, method="PUT", auth=owner)) == {"muted": ["message", "review"], "daily_email": True}
    assert "review" not in {item["kind"] for item in get(client, root + "/alerts", owner)["alerts"]}
    expect(call(client, f"/inspection-requests/{waiting['id']}/cancel", {"reason": "Ya no lo compro"}, auth=actors["outsider"]))
    assert "cancelled" in {item["kind"] for item in get(client, root + "/alerts", owner)["alerts"]}
    assert call(client, root + "/alerts/read", auth=owner).status_code == 204
    after = get(client, root + "/alerts", owner)
    # Reports carry the time of the visit, which this test moves to tomorrow.
    assert all(item["kind"] == "report" for item in after["alerts"] if item["unread"]) and after["settings"]["daily_email"]


def test_late_visits_and_morning_summary_are_sent_once(company_offer, runtime, monkeypatch):
    client, run, ids, actors, company_id, _, home, _ = company_offer
    _, _, messages = runtime
    owner, root = actors["owner"], f"/companies/{company_id}"
    expect(call(client, root + "/alert-settings", {"muted": [], "daily_email": True}, method="PUT", auth=owner))
    request, booking = assigned(client, ids, actors, company_id, home)
    monkeypatch.setattr(get_settings(), "expo_push_enabled", True)
    assert call(client, f"/me/push-devices/{uuid4()}", {"token": "ExpoPushToken[owner]"}, method="PUT", auth=owner).status_code == 204
    late = datetime.fromisoformat(home["starts_at"]) + timedelta(minutes=20)
    monkeypatch.setattr(alerts, "now", lambda: late)
    [alert] = [item for item in get(client, root + "/alerts", owner)["alerts"] if item["kind"] == "late"]
    assert alert["request_id"] == request["id"] and alert["evaluator_name"] == "team"
    for _ in range(2):
        run(alerts.alert_late_visits)

    async def deliveries(db):
        return [row.kind for row in await db.scalars(select(PushDelivery))]
    assert run(deliveries).count("company_late") == 1
    monkeypatch.setattr(alerts, "now", lambda: late.replace(hour=12, minute=30))
    for _ in range(2):
        run(alerts.send_daily_summaries)
    sent = [body for to, subject, body in messages() if to == "owner@example.com" and subject.startswith("Tu día en CHEQUEAO")]
    assert len(sent) == 1 and "Citas de hoy: 1" in sent[0]
    assert booking["id"]


def test_balance_withdrawal_and_monthly_report(company_offer, monkeypatch):
    client, run, ids, actors, company_id, local, _, _ = company_offer
    owner, admin, customer, root = actors["owner"], actors["admin"], actors["customer"], f"/companies/{company_id}"

    async def market_id(db):
        return str((await db.get(Provider, UUID(local["provider_id"]))).market_id)

    slot = {**local, "market_id": run(market_id)}
    checkout.publish(client, actors, slot, "center")
    options = {key: value for key, value in slot.items() if key not in {"center_id", "provider_id"}}
    [choice] = expect(call(client, "/checkout-search", {**options, "timing": "scheduled", "location": checkout.LOCATION,
                                                        "channel": "direct", "company_only": True}, auth=customer))["options"]
    quote = expect(call(client, "/checkout-quotes", choice["quote_input"], auth=customer), 201)
    paid = expect(checkout.confirm(client, quote["id"], customer), 201)
    booking = expect(call(client, f"{root}/inspection-requests/{paid['request_id']}/assign", {"evaluator_id": str(ids["team"])}, auth=owner), 201)
    empty = get(client, root + "/balance", owner)
    assert (empty["available_minor"], empty["in_review_minor"], empty["movements"], empty["account"]) == (0, 0, [], None)
    deliver(client, actors, booking, local, monkeypatch)
    review = get(client, root + "/balance", owner)
    income = review["available_minor"] + review["in_review_minor"]
    assert income > 0 and review["movements"][0]["kind"] == "evaluation" and review["movements"][0]["evaluator_name"] == "team"
    captured = get(client, f"/admin/simulated-payments/{paid['id']}", admin)
    expect(call(client, f"/admin/simulated-payments/{paid['id']}/reconcile", {
        "reference": captured["reference"], "currency": "DOP", "captured_minor": captured["captured_minor"]}, auth=admin))

    async def settle(db):
        from app.modules.payments.models.payment import Payment
        await db.execute(update(Payment).values(reconciled_at=now() - timedelta(days=60)))
    run(settle)
    ready = get(client, root + "/balance", owner)
    assert ready["available_minor"] == income and ready["in_review_minor"] == 0 and ready["fee_bps"] == 0 and ready["withdrawals_enabled"]
    account = {"bank": "Banco Popular", "holder": "Example Workshop", "account_type": "checking", "last4": "4821"}
    for role, status in (("team", 403), ("outsider", 404)):
        assert call(client, root + "/payout-account", account, method="PUT", auth=actors[role]).status_code == status
        assert call(client, root + "/balance", method="GET", auth=actors[role]).status_code == status
        assert call(client, root + "/report", method="GET", auth=actors[role]).status_code == status
    old = expect(call(client, root + "/payout-account", account, method="PUT", auth=owner))
    current = expect(call(client, root + "/payout-account", {**account, "last4": "9001"}, method="PUT", auth=owner))
    half = max(ready["minimum_minor"], income // 2)
    ask = {"id": str(uuid4()), "account_id": current["id"], "amount_minor": half, "expected_fee_minor": 0}
    withdraw = lambda **change: call(client, root + "/withdrawals", {**ask, **change}, auth=owner)
    assert withdraw(account_id=old["id"]).status_code == 404
    assert withdraw(amount_minor=income + 1).json()["code"] == "WITHDRAWAL_INSUFFICIENT_BALANCE"
    assert withdraw(expected_fee_minor=1).json()["code"] == "WITHDRAWAL_QUOTE_CHANGED"
    done = expect(withdraw())
    assert done["net_minor"] == half and expect(withdraw()) == done
    assert withdraw(amount_minor=half - 1).json()["code"] == "WITHDRAWAL_REQUEST_CONFLICT"
    left = get(client, root + "/balance", owner)
    assert left["available_minor"] == income - half and [row["kind"] for row in left["movements"]] == ["withdrawal", "evaluation"]
    assert left["movements"][0]["amount_minor"] == -half and left["movements"][0]["last4"] == "9001"

    report = get(client, root + "/report", owner)
    assert report["amount_minor"] == income and report["evaluations"] == 1 and report["withdrawals"] == 1
    assert len(report["months"]) == 6 and report["months"][-1] == {"month": report["month"], "amount_minor": income}
    assert [(row["name"], row["amount_minor"]) for row in report["people"]] == [("team", income)]
    assert [row["name"] for row in report["vehicles"]] == ["Sedán"] and [row["name"] for row in report["places"]] == ["center"]
    today = now().date()
    period = f"start={today - timedelta(days=2)}&end={today + timedelta(days=2)}&withdrawals=true"
    book = call(client, f"{root}/report/file?{period}", method="GET", auth=owner)
    with ZipFile(BytesIO(book.content)) as archive:
        assert archive.testzip() is None
        sheet = archive.read("xl/worksheets/sheet1.xml").decode()
        assert f"<v>{income / 100:.2f}</v>" in sheet and "En el local" in sheet
        assert f"<v>{half / 100:.2f}</v>" in archive.read("xl/worksheets/sheet2.xml").decode()
    pdf = call(client, f"{root}/report/file?{period}&kind=pdf", method="GET", auth=owner)
    text = PdfReader(BytesIO(pdf.content)).pages[0].extract_text()
    assert "Citas y cobros" in text and f"DOP {income / 100:,.2f}" in text and "Retiros al banco" in text
    assert call(client, f"{root}/report/file?{period}", method="GET", auth=actors["outsider"]).status_code == 404
    assert call(client, f"{root}/report/file?start={today}&end={today - timedelta(days=1)}", method="GET", auth=owner).status_code == 422
    monkeypatch.setattr(get_settings(), "payment_simulation_enabled", False)
    assert get(client, root + "/balance", owner)["withdrawals_enabled"] is False


@pytest.mark.parametrize("path", ["balance", "report", "calendar", "conversations", "alerts", "public-page"])
def test_workspace_needs_a_session(company_offer, path):
    client, _, _, _, company_id, *_ = company_offer
    assert call(client, f"/companies/{company_id}/{path}", method="GET").status_code == 401
