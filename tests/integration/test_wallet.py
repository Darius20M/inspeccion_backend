import asyncio
import json
from datetime import timedelta
from hashlib import sha1
from io import BytesIO
from urllib.parse import urlsplit
from uuid import UUID
from zipfile import ZipFile

import httpx
import jwt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs7
from cryptography.x509.oid import NameOID
from PIL import Image
from sqlalchemy import select, update

from app.core.config import get_settings
from app.core.security import now
from app.integrations.wallet import apple, google
from app.modules.companies.models.company import Company
from app.modules.inspections.models.report import InspectionReport
from app.modules.inspections.services.report import render_pending_report
from app.modules.wallet.models.wallet import WalletDevice, WalletPass
from app.modules.wallet.services import cards
from app.modules.wallet.services.content import vehicle_name
from tests.integration import test_independent_dispatch as dispatch_test
from tests.integration import test_report_care as care_test
from tests.integration.test_authentication import PASSWORD, call
from tests.integration.test_catalog_pricing import expect

pytestmark = care_test.pytestmark
runtime = care_test.runtime
marketplace = care_test.marketplace
company_offer = care_test.company_offer
fake_storage = care_test.fake_storage
dispatch_market = dispatch_test.dispatch_market
PASS_TYPE = "pass.com.chequeao.test"
REAL_SAVE = google.save


def certificate(name):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    signed = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
              .serial_number(x509.random_serial_number()).not_valid_before(now() - timedelta(days=1))
              .not_valid_after(now() + timedelta(days=30)).sign(key, hashes.SHA256()))
    return (signed.public_bytes(serialization.Encoding.PEM).decode(), key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode(), key)


@pytest.fixture
def wallet(company_offer, monkeypatch):
    signer, signer_key, _ = certificate("Pass")
    authority, _, _ = certificate("WWDR")
    _, google_key, google_private = certificate("Google")
    for key, value in {
        "WALLET_SECRET": "w" * 48, "WALLET_WEB_ORIGIN": "https://app.test", "WALLET_API_ORIGIN": "https://testserver",
        "APPLE_WALLET_PASS_TYPE_ID": PASS_TYPE, "APPLE_WALLET_TEAM_ID": "TEAM123456", "APPLE_WALLET_CERTIFICATE": signer,
        "APPLE_WALLET_PRIVATE_KEY": signer_key, "APPLE_WALLET_WWDR_CERTIFICATE": authority,
        "GOOGLE_WALLET_ISSUER_ID": "3388000000012345678", "GOOGLE_WALLET_SERVICE_ACCOUNT": "wallet@test.iam.gserviceaccount.com",
        "GOOGLE_WALLET_PRIVATE_KEY": google_key,
    }.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    apple.credentials.cache_clear()
    sent, pushed = [], []

    async def save(card_class, card):
        sent.append((card_class, card))

    async def notify(tokens):
        pushed.extend(tokens)
        return set()
    monkeypatch.setattr(google, "save", save)
    monkeypatch.setattr(apple, "notify", notify)
    yield sent, pushed, google_private.public_key()
    get_settings.cache_clear()
    apple.credentials.cache_clear()


def seal(run):
    async def due_now(db):
        (await db.scalar(select(InspectionReport))).next_attempt_at = now()
    run(due_now)
    assert run(render_pending_report)


def opened(response):
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == apple.MIME
    with ZipFile(BytesIO(response.content)) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    manifest = json.loads(files["manifest.json"])
    assert manifest == {name: sha1(data).hexdigest() for name, data in files.items() if name not in ("manifest.json", "signature")}
    assert len(pkcs7.load_der_pkcs7_certificates(files["signature"])) == 2
    return json.loads(files["pass.json"]), files


def local(url):
    parts = urlsplit(url)
    return f"{parts.path}?{parts.query}"


def test_vehicle_card_follows_the_report_and_can_be_withdrawn(company_offer, wallet, fake_storage, monkeypatch):
    sent, pushed, google_public = wallet
    client, run, actor, path, delivered = care_test.delivered_inspection(company_offer, monkeypatch)
    customer, subject = actor["customer"], {"kind": "vehicle", "booking_id": delivered["booking_id"]}
    empty = expect(call(client, "/me/wallet/passes", method="GET", auth=customer))
    assert empty == {"apple": True, "google": True, "passes": []}
    assert call(client, "/me/wallet/passes", subject, auth=customer).json()["code"] == "INSPECTION_REPORT_PENDING"
    seal(run)
    assert call(client, "/me/wallet/passes", subject, auth=actor["outsider"]).status_code == 404
    assert call(client, "/me/wallet/passes", {"kind": "vehicle"}, auth=customer).status_code == 422

    issued = expect(call(client, "/me/wallet/passes", subject, auth=customer))
    card = issued["pass"]
    assert card["booking_ids"] == [delivered["booking_id"]]
    assert expect(call(client, "/me/wallet/passes", subject, auth=customer))["pass"]["id"] == card["id"]
    claims = jwt.decode(issued["google_url"].rsplit("/", 1)[1], google_public, algorithms=["RS256"], audience="google")
    assert claims["payload"]["genericObjects"][0]["id"] == sent[-1][1]["id"]
    assert len(issued["google_url"]) < 1800

    # Safari has neither the key of the app nor the session.
    client.headers.pop("app-key")
    document, files = opened(client.get(local(issued["apple_url"])))
    assert client.get(local(issued["apple_url"])[:-2] + "xx").status_code == 410
    store = document["storeCard"]
    assert store["headerFields"][0]["value"] == "50%"
    assert [field["label"] for field in store["secondaryFields"]] == ["Último informe", "Próximo cuidado", "Pendientes"]
    assert store["secondaryFields"][2]["value"] == "1" and "voided" not in document
    assert Image.open(BytesIO(files["strip@3x.png"])).size == (1125, 432)
    banner = client.get(local(sent[-1][1]["heroImage"]["sourceUri"]["uri"]))
    assert Image.open(BytesIO(banner.content)).size == (1032, 336)
    client.headers["app-key"] = care_test.inspections_test.__dict__.get("APP_KEY") or "test-app-key-" + "a" * 40

    token = document["barcodes"][0]["message"].rsplit("/", 1)[1]
    assert run(lambda db: db.scalar(select(WalletPass.token_hash))) != token
    public = expect(call(client, f"/report-shares/{token}", method="GET"))
    assert public["expires_at"] is None and public["failed"] == 1

    service = "/wallet/apple/v1"
    registration = f"{service}/devices/phone1/registrations/{PASS_TYPE}/{card['id']}"
    header = {"Authorization": "ApplePass " + document["authenticationToken"]}
    assert call(client, registration, {"pushToken": "ab" * 32}).status_code == 401
    assert call(client, registration, {"pushToken": "ab" * 32}, extra=header).status_code == 201
    assert call(client, registration, {"pushToken": "ab" * 32}, extra=header).status_code == 200
    updates = f"{service}/devices/phone1/registrations/{PASS_TYPE}"
    first = expect(call(client, updates, method="GET"))
    assert first["serialNumbers"] == [card["id"]]
    assert call(client, f"{updates}?passesUpdatedSince={first['lastUpdated']}", method="GET").status_code == 204
    latest = f"{service}/passes/{PASS_TYPE}/{card['id']}"
    modified = call(client, latest, method="GET", extra=header).headers["last-modified"]
    assert call(client, latest, method="GET", extra={**header, "If-Modified-Since": modified}).status_code == 304

    # Nothing changed: no phone is bothered. A repaired finding reaches both wallets.
    async def look_again(db):
        await db.execute(update(WalletPass).values(checked_at=None))
    run(look_again)
    assert run(cards.refresh_wallet_pass) and not run(cards.deliver_wallet_pass) and not pushed
    expect(call(client, path + "/care-plan/findings/brakes", {"resolved": True}, method="PUT", auth=customer))
    run(look_again)
    assert run(cards.refresh_wallet_pass) and run(cards.deliver_wallet_pass)
    assert pushed == ["ab" * 32] and not run(cards.deliver_wallet_pass)
    fields = opened(call(client, latest, method="GET", extra=header))[0]["storeCard"]["secondaryFields"]
    assert (fields[1]["value"], fields[2]["value"]) == ("Al día", "0")

    withdraw = f"/me/wallet/passes/{card['id']}"
    assert call(client, withdraw, method="DELETE", auth=actor["outsider"]).status_code == 404
    assert call(client, withdraw, method="DELETE", auth=customer).status_code == 204
    assert call(client, f"/report-shares/{token}", method="GET").json()["code"] == "REPORT_SHARE_REVOKED"
    assert run(cards.refresh_wallet_pass) and run(cards.deliver_wallet_pass)
    assert not run(cards.refresh_wallet_pass)
    assert sent[-1][1]["state"] == "INACTIVE" and "barcode" not in sent[-1][1]
    retired, _ = opened(call(client, latest, method="GET", extra=header))
    assert retired["voided"] is True and "barcodes" not in retired
    assert call(client, registration, method="DELETE", extra=header).status_code == 200
    assert run(lambda db: db.scalar(select(WalletDevice))) is None
    again = expect(call(client, "/me/wallet/passes", subject, auth=customer))
    assert again["pass"]["id"] != card["id"]


def test_company_card_stops_working_while_the_company_is_suspended(company_offer, wallet):
    client, run, _, actor, company_id, *_ = company_offer
    subject = {"kind": "company", "company_id": str(company_id)}
    assert call(client, "/me/wallet/passes", subject, auth=actor["customer"]).status_code == 404
    issued = expect(call(client, "/me/wallet/passes", subject, auth=actor["owner"]))
    document, _ = opened(client.get(local(issued["apple_url"])))
    token = document["barcodes"][0]["message"].rsplit("/", 1)[1]
    assert document["storeCard"]["primaryFields"][0]["label"] == "Empresa verificada"
    profile = expect(call(client, f"/wallet/profiles/{token}", method="GET"))
    assert profile["kind"] == "company"
    [listed] = expect(call(client, "/me/wallet/passes", method="GET", auth=actor["owner"]))["passes"]
    assert listed["company_id"] == str(company_id)

    async def status(db, value):
        (await db.get(Company, UUID(str(company_id)))).status = value
    run(lambda db: status(db, "suspended"))
    assert call(client, f"/wallet/profiles/{token}", method="GET").json()["code"] == "WALLET_PASS_REVOKED"
    run(lambda db: db.execute(update(WalletPass).values(checked_at=None)))
    assert run(cards.refresh_wallet_pass) and run(cards.deliver_wallet_pass)
    assert wallet[0][-1][1]["state"] == "INACTIVE"
    run(lambda db: status(db, "approved"))
    assert call(client, f"/wallet/profiles/{token}", method="GET").status_code == 200


def test_evaluator_card_shows_the_published_profile(company_offer, wallet, dispatch_market):
    client, _, actors, _, reviewers = dispatch_market
    assert call(client, "/me/wallet/passes", {"kind": "evaluator"}, auth=actors["customer"]).status_code == 404
    issued = expect(call(client, "/me/wallet/passes", {"kind": "evaluator"}, auth=reviewers["reviewer-0"]))
    store = opened(client.get(local(issued["apple_url"])))[0]["storeCard"]
    assert store["primaryFields"][0] == {"key": "name", "label": "Verificado por CHEQUEAO", "value": "reviewer-0"}
    assert store["headerFields"][0]["value"] == "Nuevo"
    assert [field["label"] for field in store["secondaryFields"]][:2] == ["Ciudad", "Inspecciones"]
    withdraw = f"/me/wallet/passes/{issued['pass']['id']}"
    assert call(client, withdraw, method="DELETE", auth=reviewers["reviewer-1"]).status_code == 404
    assert call(client, withdraw, method="DELETE", auth=reviewers["reviewer-0"]).status_code == 204


def test_deleting_the_account_withdraws_its_card(company_offer, wallet, fake_storage, monkeypatch):
    client, run, actor, _, delivered = care_test.delivered_inspection(company_offer, monkeypatch)
    seal(run)
    subject = {"kind": "vehicle", "booking_id": delivered["booking_id"]}
    issued = expect(call(client, "/me/wallet/passes", subject, auth=actor["customer"]))
    token = opened(client.get(local(issued["apple_url"])))[0]["barcodes"][0]["message"].rsplit("/", 1)[1]
    response = call(client, "/auth/delete-account", {"password": PASSWORD}, auth=actor["customer"])
    assert response.status_code == 204, response.text
    assert call(client, f"/report-shares/{token}", method="GET").json()["code"] == "REPORT_SHARE_REVOKED"


def test_google_card_is_created_once_and_then_replaced(wallet, monkeypatch):
    seen, known = [], set()

    def answer(request):
        seen.append((request.method, request.url.path))
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "token"})
        assert request.headers["authorization"] == "Bearer token"
        key = json.loads(request.content)["id"]
        if request.method == "PUT" and key not in known:
            return httpx.Response(404)
        known.add(key)
        return httpx.Response(200, json={})
    client = httpx.AsyncClient
    monkeypatch.setattr(google.httpx, "AsyncClient", lambda **_: client(transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(google, "_access", None)
    monkeypatch.setattr(google, "_classes", set())
    for _ in range(2):
        asyncio.run(REAL_SAVE({"id": "1.class"}, {"id": "1.card"}))
    methods = [method for method, path in seen if "walletobjects" in path]
    assert methods == ["PUT", "POST", "PUT", "POST", "PUT"]


def test_cards_stay_off_without_credentials(company_offer):
    client, _, _, actor, *_ = company_offer
    overview = expect(call(client, "/me/wallet/passes", method="GET", auth=actor["customer"]))
    assert overview == {"apple": False, "google": False, "passes": []}
    response = call(client, "/me/wallet/passes", {"kind": "evaluator"}, auth=actor["team"])
    assert (response.status_code, response.json()["code"]) == (503, "WALLET_UNAVAILABLE")


def test_vehicle_names():
    assert vehicle_name("Toyota Corolla Cross 2024 · Gris", "Toyota", "Corolla Cross", "SUV") == ("Corolla Cross", "Toyota · 2024")
    assert vehicle_name("Toyota Corolla Cross 2024 · Gris", None, None, "SUV") == ("Toyota Corolla Cross", "2024")
    assert vehicle_name(None, None, None, "SUV") == ("SUV", "Tu vehículo")
