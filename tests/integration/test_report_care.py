from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import select

from app.core.security import now
from app.modules.inspections.models.care import InspectionFindingProgress, InspectionReportShare
from app.modules.inspections.models.report import InspectionReport
from app.modules.inspections.services import care as care_service
from app.modules.inspections.services import inspection as inspection_service
from app.modules.inspections.services.care import send_care_reminders
from app.modules.inspections.services.report import render_pending_report
from tests.integration import test_inspections as inspections_test
from tests.integration.test_authentication import call
from tests.integration.test_catalog_pricing import expect
from tests.integration.test_company_bookings import quote_and_submit

pytestmark = inspections_test.pytestmark
runtime = inspections_test.runtime
marketplace = inspections_test.marketplace
company_offer = inspections_test.company_offer
fake_storage = inspections_test.fake_storage

CHECKLIST = {
    "title": "Precompra con hallazgos",
    "fields": [
        {"key": "brakes", "label": "Frenos", "kind": "check"},
        {"key": "lights", "label": "Luces", "kind": "check"},
        {"key": "mileage", "label": "Kilometraje", "kind": "integer"},
    ],
    "required_photos": 0,
}


def delivered_inspection(company_offer, monkeypatch):
    client, run, ids, actor, company_id, local, _, _ = company_offer
    _, request = quote_and_submit(client, local, actor["customer"])
    booking = expect(call(client, f"/companies/{company_id}/inspection-requests/{request['id']}/assign",
                          {"evaluator_id": str(ids["team"])}, auth=actor["owner"]), 201)
    template = f"/admin/service-types/{local['service_type_id']}/inspection-templates"
    expect(call(client, template, CHECKLIST, auth=actor["admin"]))
    monkeypatch.setattr(inspection_service, "now", lambda: datetime.fromisoformat(local["starts_at"]) + timedelta(seconds=1))
    draft = expect(call(client, f"/bookings/{booking['id']}/inspection/start", auth=actor["team"]), 201)
    path = f"/inspections/{draft['id']}"
    draft = expect(call(client, path, {"revision": draft["revision"], "answers": {
        "brakes": {"value": "fail", "note": "Pastillas delanteras al 30 %", "severity": "moderate",
                   "recommendation": "Cambiarlas antes de 3 meses"},
        "lights": {"value": "pass"}, "mileage": {"value": 68_420},
    }, "odometer_km": 68_420}, method="PATCH", auth=actor["team"]))
    delivered = expect(call(client, path + "/submit", {"revision": draft["revision"]}, auth=actor["team"]))
    return client, run, actor, path, delivered


def test_customer_care_plan_tracks_findings_and_reminds_once(company_offer, monkeypatch):
    client, run, actor, path, delivered = delivered_inspection(company_offer, monkeypatch)
    customer, plan_path = actor["customer"], path + "/care-plan"
    assert call(client, plan_path, method="GET").status_code == 401
    assert call(client, plan_path, method="GET", auth=actor["outsider"]).status_code == 404
    assert call(client, plan_path, method="GET", auth=actor["team"]).status_code in {403, 404}

    plan = expect(call(client, plan_path, method="GET", auth=customer))
    assert plan["reminders"] is True
    [item] = plan["items"]
    assert item["key"] == "brakes" and item["label"] == "Frenos" and item["severity"] == "moderate"
    submitted = datetime.fromisoformat(delivered["submitted_at"])
    assert datetime.fromisoformat(item["due_at"]) == submitted + timedelta(days=90)
    assert item["resolved_at"] is None

    finding = plan_path + "/findings/brakes"
    assert call(client, plan_path + "/findings/lights", {"resolved": True}, method="PUT", auth=customer).status_code == 404
    assert call(client, finding, {"resolved": "yes"}, method="PUT", auth=customer).status_code == 422
    resolved = expect(call(client, finding, {"resolved": True}, method="PUT", auth=customer))
    assert resolved["items"][0]["resolved_at"] is not None
    reopened = expect(call(client, finding, {"resolved": False}, method="PUT", auth=customer))
    assert reopened["items"][0]["resolved_at"] is None

    muted = expect(call(client, plan_path, {"reminders": False}, method="PUT", auth=customer))
    assert muted["reminders"] is False
    reminder_day = submitted + timedelta(days=80)
    monkeypatch.setattr(care_service, "now", lambda: reminder_day)
    monkeypatch.setattr(care_service, "_next_scan", None)
    run(send_care_reminders)
    assert run(lambda db: db.scalar(select(InspectionFindingProgress))) is None

    expect(call(client, plan_path, {"reminders": True}, method="PUT", auth=customer))
    monkeypatch.setattr(care_service, "_next_scan", None)
    run(send_care_reminders)
    first = run(lambda db: db.scalar(select(InspectionFindingProgress.reminded_at)))
    assert first == reminder_day
    monkeypatch.setattr(care_service, "now", lambda: reminder_day + timedelta(days=1))
    monkeypatch.setattr(care_service, "_next_scan", None)
    run(send_care_reminders)
    assert run(lambda db: db.scalar(select(InspectionFindingProgress.reminded_at))) == first
    me = expect(call(client, "/me", method="GET", auth=customer))["id"]
    overview = run(lambda db: care_service.customer_care_overview(db, UUID(me)))
    assert overview["care_pending"] == [{"booking_id": UUID(delivered["booking_id"]), "vehicle_description": None,
                                         "pending": 1, "next_due_at": submitted + timedelta(days=90)}]
    assert [row["label"] for row in overview["care_reminders"]] == ["Frenos"]
    resolved = expect(call(client, finding, {"resolved": True}, method="PUT", auth=customer))
    overview = run(lambda db: care_service.customer_care_overview(db, UUID(me)))
    assert overview == {"care_pending": [], "care_reminders": []}
    reopened = expect(call(client, finding, {"resolved": False}, method="PUT", auth=customer))
    assert reopened["items"][0]["resolved_at"] is None


def test_report_share_links_are_sealed_revocable_and_expire(company_offer, fake_storage, monkeypatch):
    client, run, actor, path, _ = delivered_inspection(company_offer, monkeypatch)
    customer, shares = actor["customer"], path + "/report/shares"
    options = {"audience": "buyer", "include_photos": True, "show_vin": False, "expires_in_days": 7}
    assert call(client, shares, options, auth=customer).json()["code"] == "INSPECTION_REPORT_PENDING"
    async def due_now(db):
        (await db.scalar(select(InspectionReport))).next_attempt_at = now()
    run(due_now)
    assert run(render_pending_report)
    report = run(lambda db: db.scalar(select(InspectionReport)))

    assert call(client, shares, options, auth=actor["outsider"]).status_code == 404
    assert call(client, shares, {**options, "expires_in_days": 5}, auth=customer).status_code == 422
    assert call(client, shares, {**options, "audience": "friend"}, auth=customer).status_code == 422
    created = expect(call(client, shares, options, auth=customer), 201)
    token = created["token"]
    assert len(token) == 32 and created["code"] == report.sha256[:8].upper()
    stored = run(lambda db: db.scalar(select(InspectionReportShare)))
    assert stored.token_hash != token and token not in stored.token_hash

    public = expect(call(client, f"/report-shares/{token}", method="GET"))
    assert public["code"] == created["code"] and public["sha256"] == report.sha256
    assert public["passed"] == 1 and public["failed"] == 1 and public["not_applicable"] == 0
    assert public["findings"] == [{"label": "Frenos", "severity": "moderate", "note": "Pastillas delanteras al 30 %",
                                   "recommendation": "Cambiarlas antes de 3 meses"}]
    assert public["photos"] == [] and public["photo_count"] == 0 and public["odometer_km"] == 68_420
    assert public["evaluator_name"] and public["evaluator_reviews"] == 0
    [listed] = expect(call(client, shares, method="GET", auth=customer))
    assert listed["view_count"] == 1 and listed["last_viewed_at"] is not None and "token" not in listed

    assert call(client, "/report-shares/" + "A" * 32, method="GET").json()["code"] == "REPORT_SHARE_NOT_FOUND"
    assert call(client, "/report-shares/short", method="GET").status_code == 404
    assert call(client, f"{shares}/{listed['id']}", method="DELETE", auth=actor["outsider"]).status_code == 404
    assert call(client, f"{shares}/{listed['id']}", method="DELETE", auth=customer).status_code == 204
    revoked = call(client, f"/report-shares/{token}", method="GET")
    assert revoked.status_code == 410 and revoked.json()["code"] == "REPORT_SHARE_REVOKED"

    second = expect(call(client, shares, {**options, "show_vin": True}, auth=customer), 201)

    async def expire(db):
        share = await db.get(InspectionReportShare, second["share"]["id"])
        share.created_at = now() - timedelta(days=8)
        share.expires_at = now() - timedelta(days=1)
    run(expire)
    expired = call(client, f"/report-shares/{second['token']}", method="GET")
    assert expired.status_code == 410 and expired.json()["code"] == "REPORT_SHARE_EXPIRED"
