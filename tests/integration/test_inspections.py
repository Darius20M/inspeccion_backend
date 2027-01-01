from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from hashlib import sha256
from io import BytesIO
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import pytest
from PIL import Image
from pypdf import PdfReader
from sqlalchemy import select

from app.core.config import get_settings
from app.core.security import now
from app.integrations.storage import client as storage
from app.modules.bookings.models.journey import BookingJourney
from app.modules.inspections.models.report import InspectionReport
from app.modules.inspections.services import inspection as inspection_service
from app.modules.inspections.services import report as report_service
from app.modules.inspections.services.report import render_pending_report
from app.modules.providers.models.provider import Provider
from app.modules.storage.models.evidence import Evidence
from app.modules.storage.services.evidence import clean_evidence
from app.modules.users.models.user import CustomerProfile
from app.modules.vehicles.models.intelligence import VinLookupCache
from app.modules.vehicles.models.vehicle import VehicleModel
from app.modules.vehicles.services import intelligence as vehicle_lookup
from app.modules.vehicles.services.intelligence_data import normalize_intelligence
from tests.integration import test_company_bookings as bookings_test
from tests.integration import test_checkout as checkout_test
from tests.integration import test_independent_dispatch as dispatch_test
from tests.integration.test_authentication import call
from tests.integration.test_catalog_pricing import expect
from tests.integration.test_company_bookings import quote_and_submit
from tests.integration.test_independent_dispatch import invitations, preview

pytestmark = bookings_test.pytestmark
runtime = bookings_test.runtime
marketplace = bookings_test.marketplace
company_offer = bookings_test.company_offer
dispatch_market = dispatch_test.dispatch_market

CHECKLIST = {
    "title": "Precompra de prueba",
    "fields": [
        {"key": "brakes", "label": "Frenos", "kind": "check"},
        {"key": "mileage", "label": "Kilometraje", "kind": "integer"},
        {"key": "body", "label": "Carrocería", "kind": "text", "required": False},
    ],
    "required_photos": 1,
}


@pytest.fixture
def fake_storage(monkeypatch):
    objects = {}

    def url(key, *arguments):
        return f"https://mock-r2.invalid/{key}"

    def read(key, size):
        if key not in objects:
            raise storage.ObjectMissing
        value = objects[key]
        if len(value) != size:
            raise storage.InvalidObjectSize
        return value

    def write(key, contents, mime):
        objects[key] = contents

    def delete(key):
        objects.pop(key, None)

    monkeypatch.setattr(storage, "upload_url", url)
    monkeypatch.setattr(storage, "download_url", url)
    monkeypatch.setattr(storage, "read_object", read)
    monkeypatch.setattr(storage, "write_object", write)
    monkeypatch.setattr(storage, "delete_object", delete)
    return objects


def start_payload(photo, client_id, content_type="image/jpeg"):
    return {"client_id": str(client_id), "content_type": content_type,
            "size_bytes": len(photo), "sha256": sha256(photo).hexdigest(), "caption": "Vista frontal"}


def sample_photo():
    with Image.new("RGB", (64, 48), "#b33834") as image, BytesIO() as stream:
        metadata = Image.Exif()
        metadata[0x010E] = "sensitive metadata for testing"
        image.save(stream, format="JPEG", exif=metadata)
        return stream.getvalue()


def test_inspection_details_only_include_customer_contact_for_the_assigned_evaluator(company_offer):
    client, run, ids, actor, company_id, local, _, _ = company_offer
    _, request = quote_and_submit(client, local, actor["customer"])
    booking = expect(call(client, f"/companies/{company_id}/inspection-requests/{request['id']}/assign",
                          {"evaluator_id": str(ids["team"])}, auth=actor["owner"]), 201)

    async def details_fixture(db):
        db.add(CustomerProfile(user_id=ids["customer"], phone="+1 809 555 0144", city="Santo Domingo"))
        arrived = now() - timedelta(minutes=5)
        db.add(BookingJourney(booking_id=UUID(booking["id"]), departed_at=now() - timedelta(minutes=20),
                              arrived_at=arrived, received_at=arrived))

    run(details_fixture)
    booking_url = f"/bookings/{booking['id']}"
    assert expect(call(client, booking_url, auth=actor["team"], method="GET")) == booking
    endpoint = booking_url + "?include_evaluator_details=true"
    detail = expect(call(client, endpoint, auth=actor["team"], method="GET"))["evaluator_details"]
    assert detail["customer"] == {"full_name": "customer", "email": "customer@example.com",
                                  "phone": "+1 809 555 0144", "city": "Santo Domingo"}
    assert detail["requested_at"] and detail["departed_at"] and detail["arrived_at"]
    assert detail["service_name"] and detail["vehicle_class"] and detail["timezone"]
    assert detail["meeting_address"] is None
    for person in ("customer", "owner"):
        assert "evaluator_details" not in expect(call(client, endpoint, auth=actor[person], method="GET"))
    assert call(client, endpoint, auth=actor["busy"], method="GET").status_code == 404


def test_company_inspection_verifies_private_evidence_and_delivers_pdf(company_offer, fake_storage, monkeypatch):
    client, run, ids, actor, company_id, local, _, _ = company_offer

    async def decode_inspected_vin(vin):
        assert vin == "JM3KFACM9L0123456"
        data = normalize_intelligence({
            "valid": True, "vin": vin, "vehicle": {"make": "Mazda", "model": "CX-5", "year": 2020},
            "complaints": {"top_components": [{"component": "ENGINE", "count": 7}]},
        }, vin, now())
        return "found", data

    monkeypatch.setattr(vehicle_lookup, "upstream_lookup", decode_inspected_vin)
    _, request = quote_and_submit(client, local, actor["customer"])
    booking = expect(call(client, f"/companies/{company_id}/inspection-requests/{request['id']}/assign",
                          {"evaluator_id": str(ids["team"])}, auth=actor["owner"]), 201)
    template_endpoint = f"/admin/service-types/{local['service_type_id']}/inspection-templates"
    assert call(client, template_endpoint, CHECKLIST, auth=actor["owner"]).status_code == 403
    created = expect(call(client, template_endpoint, CHECKLIST, auth=actor["admin"]))
    assert expect(call(client, template_endpoint, CHECKLIST, auth=actor["admin"])) == created
    start = f"/bookings/{booking['id']}/inspection/start"
    assert call(client, start, auth=actor["team"]).status_code == 409
    starts = datetime.fromisoformat(local["starts_at"]) + timedelta(seconds=1)
    monkeypatch.setattr(inspection_service, "now", lambda: starts)
    monkeypatch.setattr(report_service, "now", lambda: starts)
    assert call(client, start, auth=actor["owner"]).status_code == 404
    assert call(client, start, auth=actor["busy"]).status_code == 404
    draft = expect(call(client, start, auth=actor["team"]), 201)
    assert expect(call(client, start, auth=actor["team"])) == draft
    assert draft["template"]["version"] == 1 and draft["status"] == "draft"
    assert draft["vin"] is None and draft["odometer_km"] is None
    modified = expect(call(client, template_endpoint, {**CHECKLIST, "title": "Otra revisión"}, auth=actor["admin"]))
    assert modified["version"] == 2

    endpoint = f"/inspections/{draft['id']}"
    assert call(client, endpoint, method="GET", auth=actor["customer"]).status_code == 404
    # The company follows the draft, and only reads it.
    for path in (endpoint, f"/bookings/{booking['id']}/inspection"):
        assert expect(call(client, path, method="GET", auth=actor["owner"]))["status"] == "draft"
        assert call(client, path, method="GET", auth=actor["busy"]).status_code == 404
        assert call(client, path, method="GET", auth=actor["outsider"]).status_code == 404
    assert expect(call(client, endpoint + "/evidence", method="GET", auth=actor["owner"])) == []
    assert call(client, endpoint, {"revision": 1, "notes": "Ajena"}, method="PATCH", auth=actor["owner"]).status_code == 404
    assert call(client, endpoint + "/submit", {"revision": 1}, auth=actor["owner"]).status_code == 404
    assert call(client, endpoint + "/submit", {"revision": 1}, auth=actor["team"]).json()["code"] == "CHECKLIST_INCOMPLETE"
    assert call(client, endpoint, {"revision": 1, "answers": {"mileage": {"value": "100"}}},
                method="PATCH", auth=actor["team"]).status_code == 422
    for invalid in ({"vin": "invalid-vin"}, {"odometer_km": -1}, {"odometer_km": "42100"}):
        assert call(client, endpoint, {"revision": 1, **invalid}, method="PATCH", auth=actor["team"]).status_code == 422
    assert call(client, endpoint, {"revision": 1, "vin": "JM3KFACM9L0123456"},
                method="PATCH", auth=actor["customer"]).status_code == 404
    lookup = expect(call(client, "/vehicle-intelligence/lookup", {"vin": "JM3KFACM9L0123456"}, auth=actor["team"]))
    assert lookup["intelligence"]["recommendations"][0]["key"] == "engine"
    draft = expect(call(client, endpoint, {"revision": 1, "answers": {"mileage": {"value": 42_100},
                "brakes": {"value": "pass", "note": "Observación <literal>"}}, "notes": "Prueba completa",
                "vin": " jm3kfacm9l0123456 ", "odometer_km": 42_100, "smart_checks": {"engine": "unverified"}},
                method="PATCH", auth=actor["team"]))
    assert draft["revision"] == 2 and draft["template"]["version"] == 1
    assert draft["vin"] == "JM3KFACM9L0123456" and draft["odometer_km"] == 42_100
    assert draft["smart_checks"] == {"engine": "unverified"}
    assert call(client, endpoint, {"revision": 1, "notes": "borrador antiguo"},
                method="PATCH", auth=actor["team"]).status_code == 409
    assert call(client, endpoint + "/submit", {"revision": 2},
                auth=actor["team"]).json()["code"] == "INSPECTION_PHOTOS_REQUIRED"

    photo = sample_photo()
    upload = endpoint + "/evidence/upload-url"
    upload_data = start_payload(photo, uuid4())
    assert call(client, upload, upload_data, auth=actor["customer"]).status_code == 404
    grant = expect(call(client, upload, upload_data, auth=actor["team"]))
    assert expect(call(client, upload, upload_data, auth=actor["team"]))["evidence_id"] == grant["evidence_id"]
    assert grant["headers"] == {"Content-Type": "image/jpeg", "Content-Length": str(len(photo))}
    assert call(client, upload, {**upload_data, "sha256": "a" * 64}, auth=actor["team"]).status_code == 409
    evidence = f"{endpoint}/evidence/{grant['evidence_id']}"
    staging = urlsplit(grant["upload_url"]).path.lstrip("/")
    assert call(client, evidence + "/confirm", auth=actor["team"]).status_code == 409
    fake_storage[staging] = photo[:-1] + (b"0" if photo[-1:] != b"0" else b"1")
    assert call(client, evidence + "/confirm", auth=actor["team"]).status_code == 422
    fake_storage[staging] = photo
    verified = expect(call(client, evidence + "/confirm", auth=actor["team"]))
    assert verified["status"] == "verified"
    [key] = [key for key in fake_storage if "/photos/" in key]
    committed = fake_storage[key]
    assert verified["sha256"] == sha256(committed).hexdigest()
    with Image.open(BytesIO(committed)) as normalized:
        assert normalized.format == "JPEG" and not normalized.getexif()
    fake_storage[staging] = b"unexpected overwrite of the temporary object"
    assert expect(call(client, evidence + "/confirm", auth=actor["team"])) == verified
    assert fake_storage[key] == committed

    invalid = b"not an image even when declared as JPEG"
    extra = expect(call(client, upload, start_payload(invalid, uuid4()), auth=actor["team"]))
    extra_path = f"{endpoint}/evidence/{extra['evidence_id']}"
    fake_storage[urlsplit(extra["upload_url"]).path.lstrip("/")] = invalid
    assert call(client, extra_path + "/confirm", auth=actor["team"]).status_code == 422
    assert call(client, endpoint + "/submit", {"revision": 2},
                auth=actor["team"]).json()["code"] == "INSPECTION_UPLOADS_PENDING"
    assert call(client, extra_path, method="DELETE", auth=actor["team"]).status_code == 204

    active_state = "/customer/active-state"
    initial = expect(call(client, active_state, method="GET", auth=actor["customer"]))
    assert initial["published_reports"] == []
    assert initial["reservations"][0]["booking_id"] == booking["id"]
    ticket = expect(call(client, "/customer/realtime-ticket", auth=actor["customer"]))["ticket"]
    monkeypatch.setenv("REALTIME_SNAPSHOT_SECONDS", "25")
    get_settings.cache_clear()
    with ThreadPoolExecutor(max_workers=1) as pool, client.websocket_connect("/api/v1/customer/realtime") as socket:
        socket.send_json({"type": "authenticate", "ticket": ticket})
        assert pool.submit(socket.receive_json).result(timeout=7) == initial
        finding = {"value": "fail", "note": "Observación <literal>", "severity": "critical",
                   "recommendation": "Revisar", "evidence_ids": [grant["evidence_id"]]}
        for invalid in ([str(uuid4())], [grant["evidence_id"]] * 2):
            assert call(client, endpoint, {"revision": 2, "answers": {"brakes": {**finding, "evidence_ids": invalid}}},
                        method="PATCH", auth=actor["team"]).status_code == 422
        updated = expect(call(client, endpoint, {"revision": 2, "live_field": "brakes",
                         "answers": {"brakes": finding}}, method="PATCH", auth=actor["team"]))
        snapshot = pool.submit(socket.receive_json).result(timeout=7)
        assert snapshot["reservations"][0]["inspection_revision"] == updated["revision"] == 3
        assert "critical" not in str(snapshot) and grant["evidence_id"] not in str(snapshot)
        assert call(client, evidence, method="DELETE", auth=actor["team"]).status_code == 409
        submitted = expect(call(client, endpoint + "/submit", {"revision": 3}, auth=actor["team"]))
        delivered = pool.submit(socket.receive_json).result(timeout=7)
    assert delivered["reservations"] == []
    assert delivered["published_reports"] == [{
        "booking_id": booking["id"], "service_name": "Inspección precompra",
        "submitted_at": datetime.fromisoformat(submitted["submitted_at"]).isoformat(),
    }]
    assert expect(call(client, active_state, method="GET", auth=actor["outsider"]))["published_reports"] == []
    customer_report = expect(call(client, f"/bookings/{booking['id']}/inspection", method="GET", auth=actor["customer"]))
    assert customer_report == submitted
    assert customer_report["answers"]["brakes"] == finding
    assert submitted["status"] == "submitted" and submitted["report_status"] == "pending"
    assert expect(call(client, endpoint + "/submit", {"revision": 3}, auth=actor["team"])) == submitted
    assert call(client, endpoint, {"revision": 3, "notes": "alteración"},
                method="PATCH", auth=actor["team"]).status_code == 409
    assert call(client, endpoint, {"revision": 3, "vin": None, "odometer_km": None},
                method="PATCH", auth=actor["team"]).status_code == 409
    assert call(client, evidence, method="DELETE", auth=actor["team"]).status_code == 409
    assert call(client, evidence + "/download", method="GET", auth=actor["outsider"]).status_code == 404
    assert expect(call(client, evidence + "/download", method="GET", auth=actor["customer"]))["download_url"]
    assert call(client, endpoint + "/report", method="GET", auth=actor["busy"]).status_code == 404
    file_endpoint = endpoint + "/report/file"
    assert call(client, file_endpoint, method="GET", auth=actor["customer"]).json()["code"] == "INSPECTION_REPORT_PENDING"

    write = storage.write_object

    def fail_report(key, content, content_type):
        if content_type == "application/pdf":
            raise storage.StorageUnavailable
        write(key, content, content_type)

    monkeypatch.setattr(storage, "write_object", fail_report)
    assert run(render_pending_report)
    pending = expect(call(client, endpoint + "/report", method="GET", auth=actor["customer"]))
    assert pending["status"] == "pending" and pending["download_url"] is None

    async def force_due(db):
        report = await db.scalar(select(InspectionReport))
        assert report.attempts == 1
        report.next_attempt_at = now()
        for item in (await db.scalars(select(Evidence))).all():
            item.cleanup_at = now()
    run(force_due)
    monkeypatch.setattr(storage, "write_object", write)
    assert run(render_pending_report)
    while run(clean_evidence):
        pass
    assert staging not in fake_storage and fake_storage[key] == committed

    ready = expect(call(client, endpoint + "/report", method="GET", auth=actor["customer"]))
    assert ready["status"] == "ready"
    binary = fake_storage[urlsplit(ready["download_url"]).path.lstrip("/")]
    assert ready["size_bytes"] == len(binary) and ready["sha256"] == sha256(binary).hexdigest()
    download = call(client, file_endpoint, method="GET", auth=actor["customer"])
    assert download.status_code == 200 and download.content == binary
    assert download.headers["content-type"] == "application/pdf"
    assert download.headers["content-disposition"].startswith('attachment; filename="chequeao-')
    assert download.headers["cache-control"] == "private, no-store"
    assert call(client, file_endpoint, method="GET", auth=actor["outsider"]).status_code == 404
    assert call(client, file_endpoint, method="GET", auth=actor["busy"]).status_code == 404
    report_object = urlsplit(ready["download_url"]).path.lstrip("/")
    fake_storage[report_object] = binary[:-1] + bytes([binary[-1] ^ 1])
    corrupted = call(client, file_endpoint, method="GET", auth=actor["customer"])
    assert corrupted.status_code == 503 and corrupted.json()["code"] == "INSPECTION_STORAGE_UNAVAILABLE"
    fake_storage[report_object] = binary
    pdf = PdfReader(BytesIO(binary))
    assert pdf.metadata.author == "CHEQUEAO"
    text = "".join(page.extract_text() for page in pdf.pages)
    assert "Gravedad: Crítica" in text and "Evidencias: Foto 1" in text and "Revisar" in text
    assert "Frenos: Requiere atención" in text and "Kilometraje: 42100" in text and "<literal>" in text
    assert "VIN: JM3KFACM9L0123456" in text and "Kilometraje observado: 42100 km" in text
    assert "Inteligencia vehicular" in text and "Mazda CX-5 2020" in text
    assert sum(len(page.images) for page in pdf.pages) >= 2  # Brand and customer evidence.
    assert expect(call(client, endpoint, method="GET", auth=actor["owner"]))["report_status"] == "ready"


def test_checkout_reuses_decoded_vin_and_freezes_published_data(company_offer, fake_storage, monkeypatch):
    client, run, ids, actor, company_id, local, _, _ = company_offer
    monkeypatch.setenv("PAYMENT_SIMULATION_ENABLED", "true")
    get_settings.cache_clear()
    vin = "5NPLM4AG7MH009968"
    model_id = uuid4()

    async def catalog_fixture(db):
        db.add(VehicleModel(id=model_id, make="Hyundai", model="Elantra", category_code="sedan",
                            priority=1, search_text="hyundai elantra"))
        provider = await db.get(Provider, UUID(local["provider_id"]))
        return str(provider.market_id)

    market_id = run(catalog_fixture)
    requests = []

    async def fetch(code):
        requests.append(code)
        if code != vin:
            return "unavailable", None
        return "found", normalize_intelligence({
            "valid": True, "vin": vin, "vehicle": {"make": "Hyundai", "model": "Elantra", "year": 2021, "trim": "SEL"},
            "validation": {"checksum": {"valid": True}},
            "fuel_economy": {"available": False, "mpg_range": {"unit": "mpg", "city": {"min": 31, "max": 33}}},
            "tire_placard": {"vehicles": [
                {"model_year": 2020, "cold_pressure_psi": {"front": 37}},
                {"model_year": 2021, "tested_as": "Elantra SE", "tires": {"front": "205/55R16"},
                 "cold_pressure_psi": {"front": 33}, "cold_pressure_kpa": {"front": 230}},
            ]},
            "photos": {"items": [
                {"phase": "post_test", "model_year": 2021, "thumbnail_url": "https://mcp.vin/nhtsa-photos/9/post.webp"},
                {"phase": "pre_test", "model_year": 2021, "thumbnail_url": "https://mcp.vin/nhtsa-photos/9/pre.webp"},
            ]},
            "recalls": {"recalls": [{"campaign_number": "24V879000", "component": "BACK OVER PREVENTION: SENSING SYSTEM: CAMERA",
                                    "report_received_date": "2024-11-21"}]},
            "complaints": {"top_components": [{"component": "ELECTRICAL SYSTEM", "count": 31}]},
        }, code, now())

    monkeypatch.setattr(vehicle_lookup, "upstream_lookup", fetch)
    path = "/vehicle-intelligence/lookup"
    assert call(client, path, {"vin": vin}).status_code == 401
    assert call(client, path, {"vin": "invalid"}, auth=actor["customer"]).status_code == 422
    decoded = expect(call(client, path, {"vin": vin.lower()}, auth=actor["customer"]))
    assert decoded["status"] == "found" and decoded["catalog_model"]["id"] == str(model_id)
    assert decoded["intelligence"]["consumption"] == [{"label": "Ciudad", "value": "31–33 MPG"}]
    assert decoded["intelligence"]["checksum_valid"] is True
    assert [entry["value"] for entry in decoded["intelligence"]["tire_reference"]] == ["205/55R16", "33 psi / 230 kPa"]
    assert decoded["intelligence"]["photo_url"].endswith("/pre.webp")
    assert expect(call(client, path, {"vin": vin}, auth=actor["customer"])) == decoded
    missing = "1HGCM82633A004352"
    for _ in range(2):
        assert expect(call(client, path, {"vin": missing}, auth=actor["customer"])) == {"status": "unavailable"}
    assert requests == [vin, missing]

    slot = {**local, "market_id": market_id}
    checkout_test.publish(client, actor, slot, "center")
    quote = expect(call(client, "/checkout-quotes", {
        **slot, "location": checkout_test.LOCATION, "timing": "scheduled", "channel": "direct",
        "vehicle_model_id": str(model_id), "vehicle_year": 2021, "vin": vin, "vehicle_details": {"trim": "SE"},
    }, auth=actor["customer"]), 201)
    checkout = expect(checkout_test.confirm(client, quote["id"], actor["customer"]), 201)
    booking = expect(call(client, f"/companies/{company_id}/inspection-requests/{checkout['request_id']}/assign",
                          {"evaluator_id": str(ids["team"])}, auth=actor["owner"]), 201)
    expect(call(client, f"/admin/service-types/{local['service_type_id']}/inspection-templates", {
        "title": "Precompra", "fields": [{"key": "backup_camera", "label": "Cámara de reversa", "kind": "check"}],
    }, auth=actor["admin"]))
    inspection_time = datetime.fromisoformat(local["starts_at"]) + timedelta(seconds=1)
    monkeypatch.setattr(inspection_service, "now", lambda: inspection_time)
    booking_path = f"/bookings/{booking['id']}/inspection"
    draft = expect(call(client, booking_path + "/start", auth=actor["team"]), 201)
    assert draft["vin"] == vin and draft["vehicle_intelligence"]["details"]["trim"] == "SEL"
    assert draft["customer_vehicle_details"]["trim"] == "SE"
    assert call(client, booking_path, method="GET", auth=actor["outsider"]).status_code == 404
    inspection_path = f"/inspections/{draft['id']}"
    assert {point["key"] for point in draft["vehicle_intelligence"]["recommendations"]} == {"camera", "electrical"}
    for token, key, status in [(actor["customer"], "electrical", 404), (actor["team"], "unknown_part", 422)]:
        assert call(client, inspection_path, {"revision": 1, "smart_checks": {key: "fail"}}, auth=token,
                    method="PATCH").status_code == status
    saved = expect(call(client, inspection_path, {"revision": 1, "answers": {
        "backup_camera": {"value": "pass"},
    }, "smart_checks": {"camera": "pass", "electrical": "fail"}}, auth=actor["team"], method="PATCH"))
    assert saved["smart_checks"] == {"camera": "pass", "electrical": "fail"}
    delivered = expect(call(client, inspection_path + "/submit", {"revision": saved["revision"]}, auth=actor["team"]))
    assert delivered["related_vehicle_findings"][0]["result"] == "pass"
    assert delivered["related_vehicle_findings"][0]["recall_codes"] == ["24V879000"]
    assert requests == [vin, missing]

    async def replace_cached_trim(db):
        row = await db.get(VinLookupCache, vin)
        row.intelligence = {**row.intelligence, "details": {"trim": "Limited"}}

    run(replace_cached_trim)
    read = expect(call(client, booking_path, method="GET", auth=actor["customer"]))
    assert read["vehicle_intelligence"]["details"]["trim"] == "SEL"
    assert read["smart_checks"] == saved["smart_checks"]
    monkeypatch.setattr(report_service, "now", lambda: inspection_time)
    assert run(render_pending_report)
    report_key = next(key for key in fake_storage if key.endswith(".pdf"))
    pdf = PdfReader(BytesIO(fake_storage[report_key]))
    published_text = " ".join(page.extract_text() for page in pdf.pages)
    assert "24V879000" in published_text
    assert "Sistema eléctrico: Anomalía detectada" in published_text
    assert "33 psi / 230 kPa" in published_text


def test_only_customer_can_rate_a_delivered_inspection_once(company_offer, monkeypatch):
    client, _, ids, actor, company_id, local, _, _ = company_offer
    customer, evaluator = actor["customer"], actor["team"]
    _, request = quote_and_submit(client, local, customer)
    booking = expect(call(client, f"/companies/{company_id}/inspection-requests/{request['id']}/assign",
                          {"evaluator_id": str(ids["team"])}, auth=actor["owner"]), 201)
    booking_path = f"/bookings/{booking['id']}"
    rating_path = booking_path + "/inspection-rating"
    summary_path = "/me/evaluator/inspection-ratings"
    empty_summary = {"average": None, "count": 0, "recent_comments": [], "recent_ratings": []}
    assert expect(call(client, summary_path, auth=evaluator, method="GET")) == empty_summary
    assert call(client, summary_path, auth=customer, method="GET").status_code == 403
    assert call(client, rating_path, {"stars": 4}, auth=customer, method="PUT").json()["code"] == "INSPECTION_RATING_UNAVAILABLE"

    template = f"/admin/service-types/{local['service_type_id']}/inspection-templates"
    expect(call(client, template, {**CHECKLIST, "required_photos": 0}, auth=actor["admin"]))
    monkeypatch.setattr(inspection_service, "now", lambda: datetime.fromisoformat(local["starts_at"]) + timedelta(seconds=1))
    draft = expect(call(client, booking_path + "/inspection/start", auth=evaluator), 201)
    assert call(client, rating_path, auth=customer, method="GET").status_code == 409
    company_path = f"/companies/{company_id}"
    running = expect(call(client, company_path + "/summary", auth=actor["owner"], method="GET"))
    assert running["in_progress"] == 1 and running["completed_this_week"] == 0
    assert running["team"][0]["id"] == str(ids["team"]) and running["team"][0]["status"] == "evaluating"
    assert running["team"][0]["progress"] == {"recorded": 0, "total": len(CHECKLIST["fields"]), "current": None}
    reviews_path = company_path + "/reviews"
    nothing = {"count": 0, "average": None, "by_stars": [0] * 5, "evaluators": [], "reviews": []}
    assert expect(call(client, reviews_path, auth=actor["owner"], method="GET")) == nothing
    assert call(client, reviews_path, auth=evaluator, method="GET").status_code == 403
    assert call(client, reviews_path, auth=actor["outsider"], method="GET").status_code == 404
    [listed] = expect(call(client, company_path + "/inspection-requests", auth=actor["owner"], method="GET"))
    assert listed["inspection_status"] == "draft" and listed["inspection_started_at"]
    inspection_path = f"/inspections/{draft['id']}"
    draft = expect(call(client, inspection_path, {"revision": draft["revision"], "answers": {
        "brakes": {"value": "pass"}, "mileage": {"value": 42_100},
    }}, method="PATCH", auth=evaluator))
    delivered = expect(call(client, inspection_path + "/submit", {"revision": draft["revision"]}, auth=evaluator))
    assert delivered["report_status"] == "pending"
    finished = expect(call(client, company_path + "/summary", auth=actor["owner"], method="GET"))
    assert finished["in_progress"] == 0 and finished["completed_this_week"] == 1
    assert finished["team"][0]["status"] == "free"
    assert call(client, rating_path, {"stars": 4}, auth=actor["outsider"], method="PUT").status_code == 404
    assert call(client, rating_path, auth=evaluator, method="GET").status_code == 403
    assert call(client, rating_path, method="GET").status_code == 401
    assert call(client, rating_path, auth=customer, method="GET").json() is None
    [history_item] = expect(call(client, "/bookings", auth=customer, method="GET"))
    assert history_item["service_rating"] == {"stars": None}

    for invalid in ({"stars": 0}, {"stars": 6}, {"stars": True}, {"stars": "5"},
                    {"stars": 4, "comment": "A" * 501}, {"stars": 4, "comment": "\x00"}):
        assert call(client, rating_path, invalid, auth=customer, method="PUT").status_code == 422

    def rate(stars):
        return call(client, rating_path, {"stars": stars, "comment": "  Llegó a tiempo.  "}, auth=customer, method="PUT")

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(rate, [4, 5]))
    assert sorted(response.status_code for response in results) == [201, 409]
    saved = next(response.json() for response in results if response.status_code == 201)
    rejected = next(response.json() for response in results if response.status_code == 409)
    assert rejected["code"] == "INSPECTION_RATING_ALREADY_SUBMITTED"
    assert saved["comment"] == "Llegó a tiempo." and expect(rate(saved["stars"])) == saved
    assert expect(call(client, rating_path, auth=customer, method="GET")) == saved
    [history_item] = expect(call(client, "/bookings", auth=customer, method="GET"))
    assert history_item["service_rating"] == {"stars": saved["stars"]}
    summary = expect(call(client, summary_path, auth=evaluator, method="GET"))
    assert summary == {
        "average": saved["stars"], "count": 1, "recent_comments": [saved],
        "recent_ratings": [{**saved, "booking_id": booking["id"]}],
    }
    feed = "/evaluator/notifications"
    assert expect(call(client, feed, auth=evaluator, method="GET"))["events"] == []
    [notice] = expect(call(client, feed + "?include_ratings=true", auth=evaluator, method="GET"))["events"]
    assert notice["kind"] == "rating" and notice["stars"] == saved["stars"] and notice["booking_id"] == booking["id"]
    assert call(client, feed + "/read", {"keys": [notice["key"]]}, auth=evaluator, method="PUT").status_code == 204
    assert expect(call(client, feed + "?include_ratings=true", auth=evaluator, method="GET"))["events"] == []
    rated_booking = summary["recent_ratings"][0]["booking_id"]
    published = expect(call(client, f"/bookings/{rated_booking}/inspection", auth=evaluator, method="GET"))
    assert published["id"] == delivered["id"] and published["status"] == "submitted"
    assert expect(call(client, summary_path, auth=actor["busy"], method="GET")) == empty_summary
    public_path = f"/providers/{local['provider_id']}/profile"
    public = expect(call(client, public_path, method="GET"))
    assert public["completed_inspections"] == 1
    assert public["rating_count"] == 1 and public["recent_reviews"] == []

    # The stars reach the company; a comment the customer kept private does not.
    private = expect(call(client, reviews_path + f"?evaluator_id={ids['team']}", auth=actor["owner"], method="GET"))
    assert private["count"] == 1 and private["average"] == saved["stars"] and private["by_stars"][5 - saved["stars"]] == 1
    assert private["evaluators"][0]["evaluator_id"] == str(ids["team"]) and private["evaluators"][0]["latest_comment"] is None
    [seen] = private["reviews"]
    assert seen["booking_id"] == booking["id"] and seen["comment"] is None and seen["comment_private"] is True
    assert expect(call(client, reviews_path + f"?evaluator_id={ids['busy']}", auth=actor["owner"], method="GET"))["reviews"] == []
    assert expect(call(client, reviews_path + f"?before={booking['id']}", auth=actor["owner"], method="GET"))["reviews"] == []
    [listed] = expect(call(client, company_path + "/inspection-requests", auth=actor["owner"], method="GET"))
    assert listed["review"] == {"stars": saved["stars"], "comment": None, "comment_private": True}

    review_data = {"stars": saved["stars"], "comment": saved["comment"]}
    assert call(client, rating_path, {**review_data, "publish_comment": True, "comment": "cliente@example.com"},
                auth=customer, method="PUT").status_code == 422
    assert call(client, rating_path, {**review_data, "publish_comment": True},
                auth=actor["outsider"], method="PUT").status_code == 404
    assert expect(call(client, rating_path, {**review_data, "publish_comment": True},
                       auth=customer, method="PUT"))["publish_comment"] is True
    shared = expect(call(client, reviews_path, auth=actor["owner"], method="GET"))
    assert shared["reviews"][0]["comment"] == saved["comment"] and shared["evaluators"][0]["latest_comment"] == saved["comment"]
    [review] = expect(call(client, public_path, method="GET"))["recent_reviews"]
    assert review == {"stars": saved["stars"], "comment": saved["comment"], "date": saved["created_at"][:10], "reply": None}
    assert expect(rate(saved["stars"]))["publish_comment"] is True
    expect(call(client, rating_path, {**review_data, "publish_comment": False}, auth=customer, method="PUT"))
    assert expect(call(client, public_path, method="GET"))["recent_reviews"] == []


def test_independent_booking_can_be_inspected_by_its_assigned_provider(dispatch_market, fake_storage, monkeypatch):
    client, _, actors, slot, reviewers = dispatch_market
    customer = actors["customer"]
    expect(call(client, f"/admin/service-types/{slot['service_type_id']}/inspection-templates",
                {**CHECKLIST, "required_photos": 0}, auth=actors["admin"]))
    request = expect(call(client, "/independent-requests", {**slot, "modality": "center"}, auth=customer,
                          extra={"Idempotency-Key": "independent-inspection"}), 201)
    assigned, invitation = next(iter(invitations(client, reviewers).items()))
    price = preview(client, reviewers[assigned], invitation["id"])
    proposal = expect(call(client, f"/dispatch-invitations/{invitation['id']}/proposals",
                           {"quote_id": price["id"]}, auth=reviewers[assigned]), 201)
    booking = expect(call(client, f"/independent-requests/{request['id']}/proposals/{proposal['id']}/select",
                          auth=customer), 201)
    due = datetime.fromisoformat(slot["starts_at"]) + timedelta(seconds=1)
    monkeypatch.setattr(inspection_service, "now", lambda: due)
    booking_path = f"/bookings/{booking['id']}/inspection"
    another = next(name for name in reviewers if name != assigned)
    assert call(client, booking_path + "/start", auth=reviewers[another]).status_code == 404
    active = expect(call(client, booking_path + "/start", auth=reviewers[assigned]), 201)
    assert active["booking_id"] == booking["id"]
    assert call(client, booking_path, method="GET", auth=customer).status_code == 404
    endpoint = f"/inspections/{active['id']}"
    updated = expect(call(client, endpoint, {"revision": active["revision"], "answers": {
        "brakes": {"value": "pass"}, "mileage": {"value": 42_100},
    }}, method="PATCH", auth=reviewers[assigned]))
    assert expect(call(client, endpoint + "/submit", {"revision": updated["revision"]}, auth=reviewers[assigned]))["status"] == "submitted"
    rating = expect(call(client, f"/bookings/{booking['id']}/inspection-rating", {"stars": 5}, auth=customer, method="PUT"), 201)
    assert rating["stars"] == 5 and rating["comment"] is None
    assert expect(call(client, "/me/evaluator/inspection-ratings", auth=reviewers[assigned], method="GET")) == {
        "average": 5, "count": 1, "recent_comments": [],
        "recent_ratings": [{**rating, "booking_id": booking["id"]}],
    }
