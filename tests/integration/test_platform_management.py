import json
from base64 import b64encode
from datetime import timedelta
from io import BytesIO
from uuid import UUID, uuid4
from zipfile import ZipFile

import httpx
import pytest
from sqlalchemy import func, select, update

from app.core.config import get_settings
from app.core.security import now
from app.modules.auth.models.authentication import AuthAuditEvent, AuthSession, EmailOutbox
from app.modules.auth.services.staff import allowed
from app.modules.bookings.models.booking import Booking
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.checkout.services import reputation
from app.modules.inspections.models.inspection import Inspection, InspectionTemplate
from app.modules.inspections.models.rating import InspectionRating
from app.modules.notifications.models.push import PushDelivery
from app.modules.payments.models.payment import Payment, PayPalSandboxOrder
from app.modules.payments.models.withdrawal import PayoutAccount, Withdrawal, WithdrawalAllocation
from app.modules.payments.services import paypal_sandbox
from app.modules.platform.models import CompanyDocument
from app.modules.platform.settings import PayoutCriteria
from app.modules.providers.models.provider import Provider
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.users.models.user import User, UserRole
from app.workers.push_tasks import deliver_one
from tests.integration import test_checkout as checkout_tests
from tests.integration.test_authentication import call
from tests.integration.test_catalog_pricing import expect
from tests.integration.test_company_bookings import quote_and_submit
from tests.integration.test_company_workspace import picture
from tests.integration.test_platform_operations import charged, get  # noqa: F401

pytestmark = checkout_tests.pytestmark
runtime = checkout_tests.runtime
marketplace = checkout_tests.marketplace
dispatch_market = checkout_tests.dispatch_market
live_home_market = checkout_tests.live_home_market
company_offer = checkout_tests.company_offer
ROOT = "/admin/control"


def post(client, path, body, auth, status=200):
    return expect(call(client, path, body, auth=auth), status)


@pytest.fixture
def assigned_visit(live_home_market, monkeypatch):
    client, run, actors, slot, reviewers = live_home_market
    checkout_tests.publish(client, actors, slot, "home")
    return client, run, actors, slot, reviewers


def accept(client, actors, slot, reviewers):
    """An immediate visit taken by the first evaluator who received it."""
    for token in reviewers.values():
        expect(call(client, "/evaluator/search/start", checkout_tests.LOCATION, auth=token))
    checkout = checkout_tests.open_home_checkout(client, slot, actors["customer"])
    return checkout, *take(client, reviewers)


def take(client, reviewers):
    states = {name: expect(call(client, "/evaluator/search", method="GET", auth=token)) for name, token in reviewers.items()}
    name, offer = next(iter(checkout_tests.inbox(client, reviewers).items()))
    accepted = expect(call(client, f"/evaluator/requests/{offer['id']}/accept", {"search_id": states[name]["search_id"]}, auth=reviewers[name]))
    return accepted["booking_id"], reviewers[name]


def test_each_area_only_opens_its_own_paths():
    def can(method, path, *areas):
        return allowed(method, "/api/v1/admin/" + path, list(areas))

    assert allowed("PUT", "/api/v1/admin/access/1", None)
    for path in ("access/1", "control/modules/customer_booking", "control/staff", "something-new"):
        assert not can("PUT", path, *("people", "companies", "bookings", "payments", "support", "workshops", "catalog", "messages",
                                       "reports", "audit")), path
    assert can("GET", "control/inbox", "audit") and not can("POST", "control/inbox", "audit")
    assert can("GET", "control/bookings/1", "support") and not can("POST", "control/bookings/1/cancel", "support")
    assert can("POST", "control/bookings/1/refund", "payments") and not can("POST", "control/bookings/1/refund", "bookings")
    assert can("GET", "service-types", "workshops") and not can("PUT", "service-types/x", "workshops")
    assert can("PUT", "checkout-policies/a/b/c/home", "payments") and not can("GET", "control/withdrawals", "support")


def test_areas_limit_an_administrator(charged):
    client, run, actors, _, _, _ = charged
    admin, second = actors["admin"], actors["second"] if "second" in actors else actors["outsider"]
    user_id = get(client, "/me", second)["id"]
    path = f"/admin/access/{user_id}"
    assert get(client, ROOT + "/me", admin) == {"areas": None}

    async def grant(db, areas=None):
        db.add(UserRole(user_id=UUID(user_id), role="PLATFORM_ADMIN", status="active", areas=areas))
        user = await db.get_one(User, UUID(user_id))
        user.mfa_method, user.totp_secret = "totp", "encrypted"
        await db.execute(update(AuthSession).where(AuthSession.user_id == UUID(user_id)).values(client="web", mfa_verified=True))
    run(lambda db: grant(db, ["support"]))
    assert get(client, ROOT + "/me", second) == {"areas": ["support"]}
    assert call(client, ROOT + "/withdrawals", method="GET", auth=second).json()["code"] == "ADMIN_AREA_REQUIRED"
    assert call(client, path, {"enabled": True}, method="PUT", auth=second).status_code == 403
    assert call(client, f"/admin/users/{user_id}/status", {"active": False, "reason": "Cuenta duplicada"}, method="PATCH", auth=second).status_code == 403
    work = get(client, ROOT + "/inbox", second)
    assert work["counts"]["charges"] == 0 and work["charges"] == [] and get(client, ROOT + "/inbox", admin)["counts"]["charges"] == 1
    assert get(client, ROOT + "/search", admin, q="empresas")["companies"] and not get(client, ROOT + "/search", second, q="empresas")["companies"]

    assert call(client, path, {"enabled": True, "areas": []}, method="PUT", auth=admin).status_code == 422
    assert call(client, path, {"enabled": True, "areas": ["root"]}, method="PUT", auth=admin).status_code == 422
    changed = expect(call(client, path, {"enabled": True, "areas": ["payments", "audit"]}, method="PUT", auth=admin))
    assert changed["areas"] == ["audit", "payments"]
    assert get(client, ROOT + "/withdrawals", second)["total"] == 0
    assert call(client, ROOT + "/reviews", method="GET", auth=second).status_code == 403
    # An older panel that does not know the areas leaves them as they are.
    assert expect(call(client, path, {"enabled": True}, method="PUT", auth=admin))["areas"] == ["audit", "payments"]
    assert expect(call(client, path, {"enabled": True, "areas": None}, method="PUT", auth=admin))["areas"] is None
    [row] = [row for row in get(client, ROOT + "/staff", second) if row["id"] == user_id]
    assert row["areas"] is None and row["fixed"]
    # Full access is never the result of forgetting the areas.
    expect(call(client, path, {"enabled": False}, method="PUT", auth=admin))
    assert call(client, path, {"enabled": True}, method="PUT", auth=admin).json()["code"] == "ADMIN_AREAS_REQUIRED"
    assert expect(call(client, path, {"enabled": True, "areas": ["support"]}, method="PUT", auth=admin))["enabled"]


def test_withdrawals_are_paid_or_returned(assigned_visit, monkeypatch):
    client, run, actors, slot, reviewers = assigned_visit
    admin = actors["admin"]
    checkout, _, token = accept(client, actors, slot, reviewers)
    evaluator = UUID(get(client, "/me", token)["id"])
    account = {"id": str(uuid4()), "bank": "Banco Test", "holder": "Luis Peña", "account_type": "savings", "last4": "6789"}
    accounts = "/evaluator/wallet/accounts"
    assert call(client, accounts, {**account, "number": "1234500000"}, method="PUT", auth=token).status_code == 422
    assert expect(call(client, accounts, {**account, "number": "123456789"}, method="PUT", auth=token)) == account

    async def ask(db):
        provider = await db.scalar(select(Provider).where(Provider.evaluator_id == evaluator))
        saved = await db.get_one(PayoutAccount, UUID(account["id"]))
        assert "123456789" not in saved.encrypted_number
        ids = []
        for amount, number in ((100_000, saved.encrypted_number), (50_000, None)):
            row = Withdrawal(id=uuid4(), provider_id=provider.id, account_id=saved.id, bank=saved.bank, last4=saved.last4, currency="DOP",
                             gross_minor=amount, fee_minor=amount * 3 // 100, created_at=now(), holder=saved.holder,
                             account_type=saved.account_type, encrypted_number=number)
            db.add(row)
            await db.flush()
            db.add(WithdrawalAllocation(withdrawal_id=row.id, checkout_id=UUID(checkout["id"]), gross_minor=amount, fee_minor=amount * 3 // 100))
            ids.append(str(row.id))
        return ids
    first, second = run(ask)
    path = ROOT + "/withdrawals"
    page = get(client, path, admin)
    assert page["total"] == 2 and page["items"][0]["net_minor"] == 97_000 and page["items"][0]["complete_account"]
    assert "number" not in page["items"][0] and get(client, ROOT + "/inbox", admin)["counts"]["withdrawals"] == 2
    assert get(client, path, admin, q="nadie")["total"] == 0
    for action, body in (("account", None), ("paid", {"reference": "REF-0001"}), ("reject", {"reason": "No coincide"})):
        assert call(client, f"{path}/{first}/{action}", body, auth=token).status_code == 403
    assert post(client, f"{path}/{first}/account", None, admin)["number"] == "123456789"
    assert call(client, f"{path}/{second}/account", auth=admin).json()["code"] == "PAYOUT_ACCOUNT_INCOMPLETE"
    for _ in range(2):
        assert post(client, f"{path}/{first}/paid", {"reference": "REF-0001"}, admin)["status"] == "paid"
    assert call(client, f"{path}/{first}/reject", {"reason": "Tarde"}, auth=admin).json()["code"] == "WITHDRAWAL_ALREADY_REVIEWED"
    assert call(client, f"{path}/{second}/paid", {"reference": "REF-0001"}, auth=admin).json()["code"] == "SETTLEMENT_REFERENCE_CONFLICT"
    before = get(client, "/evaluator/wallet", token)["available_minor"]
    assert post(client, f"{path}/{second}/reject", {"reason": "El titular no coincide"}, admin)["status"] == "rejected"
    assert get(client, "/evaluator/wallet", token)["available_minor"] >= before

    async def check(db):
        assert await db.scalar(select(func.count()).select_from(WithdrawalAllocation)) == 1
        actions = set(await db.scalars(select(AuthAuditEvent.action)))
        assert {"payout_account_viewed", "payout_withdrawal_paid", "payout_withdrawal_rejected"} <= actions
    run(check)
    assert get(client, path, admin, status="rejected")["items"][0]["rejection_reason"] == "El titular no coincide"


def test_payout_rules_replace_the_fixed_ones(assigned_visit):
    client, _, actors, _, reviewers = assigned_visit
    path, token = ROOT + "/criteria/payout", next(iter(reviewers.values()))
    assert get(client, path, actors["admin"]) == {"minimum_dop_minor": 0, "reconciliation_age_days": 0, "evaluator_fee_bps": 300,
                                                   "company_fee_bps": 0, "required_evaluations": 15}
    rules = {"minimum_dop_minor": 0, "reconciliation_age_days": 0, "evaluator_fee_bps": 150, "company_fee_bps": 50, "required_evaluations": 3}
    assert call(client, path, {**rules, "evaluator_fee_bps": 2_001}, method="PUT", auth=actors["admin"]).status_code == 422
    expect(call(client, path, rules, method="PUT", auth=actors["admin"]))
    wallet = get(client, "/evaluator/wallet", token)
    assert wallet["fee_bps"] == 150 and wallet["required_evaluations"] == 3
    criteria = PayoutCriteria(**rules)
    assert criteria.fee(10_000) == 150 and criteria.fee(10_000, company=True) == 50


def test_admin_replaces_an_evaluator_and_cancels_without_a_charge(assigned_visit, monkeypatch):
    client, run, actors, slot, reviewers = assigned_visit
    admin, customer = actors["admin"], actors["customer"]
    checkout, booking_id, _ = accept(client, actors, slot, reviewers)
    listing = ROOT + "/bookings"
    page = get(client, listing, admin)
    [row] = page["items"]
    assert row["booking_id"] == booking_id and page["counts"]["upcoming"] == 1 == page["total"]
    assert get(client, listing, admin, state="cancelled")["total"] == 0 and get(client, listing, admin, q="nadie")["total"] == 0
    path = f"{listing}/{row['request_id']}"
    options = get(client, path + "/options", admin)
    assert options["cancel"] and options["replace"] and not options["assign"] and not options["payment"]["refundable"]
    assert call(client, path + "/cancel", {"reason": "Zona cerrada"}, auth=customer).status_code == 403
    assert call(client, path + "/refund", {"reason": "Zona cerrada"}, auth=admin).json()["code"] == "PAYMENT_NOT_REFUNDABLE"
    assert post(client, path + "/replace", {"reason": "No contesta"}, admin)["status"] == "searching"
    assert get(client, f"/checkouts/{checkout['id']}", customer)["status"] == "searching"
    assert call(client, path + "/replace", {"reason": "No contesta"}, auth=admin).status_code == 409
    history = get(client, f"/admin/evaluators/{row['evaluator_id']}/cancellation-history", admin)
    assert history["counted"] == 0

    take(client, reviewers)
    [again] = get(client, listing, admin, state="upcoming")["items"]
    assert again["evaluator_id"] != row["evaluator_id"]
    path = f"{listing}/{again['request_id']}"
    for _ in range(2):
        assert post(client, path + "/cancel", {"reason": "Zona cerrada por lluvia"}, admin)["status"] == "cancelled"
    closed = get(client, path, admin)
    assert closed["cancelled_by"] == "system" and closed["cancellation_reason"] == "Zona cerrada por lluvia" and closed["charge"] is None

    async def money(db):
        return (await db.get_one(Payment, UUID(checkout["id"]))).status
    assert run(money) == "released"
    assert not get(client, path + "/options", admin)["cancel"]


def test_admin_assigns_and_moves_company_appointments(company_offer):
    client, run, ids, actors, company_id, local, _, _ = company_offer
    admin = actors["admin"]
    _, request = quote_and_submit(client, local, actors["customer"])
    path = f"{ROOT}/bookings/{request['id']}"
    options = get(client, path + "/options", admin)
    assert options["assign"] and {row["id"] for row in options["evaluators"]} == {str(ids["team"]), str(ids["busy"])}
    assert get(client, ROOT + "/bookings", admin, state="waiting", company_id=company_id)["total"] == 1
    expect(call(client, path + "/assign", {"evaluator_id": str(ids["team"])}, auth=admin))
    options = get(client, path + "/options", admin)
    assert [row["id"] for row in options["evaluators"]] == [str(ids["busy"])]
    expect(call(client, path + "/assign", {"evaluator_id": str(ids["busy"])}, auth=admin))
    assert get(client, path, admin)["evaluator_id"] == str(ids["busy"])
    # Only appointments published with a date chosen by the customer can be moved.
    assert not options["move"] and call(client, path + "/slots", method="GET", auth=admin).json()["code"] == "BOOKING_NOT_RESCHEDULABLE"

    sheet = get(client, f"{ROOT}/companies/{company_id}", admin)
    assert sheet["bookings"]["upcoming"] == 1 and {row["id"] for row in sheet["team"]} >= {str(ids["team"]), str(ids["owner"])}
    assert sheet["finances"]["available_minor"] == 0 and sheet["account"] is None and sheet["documents"] == []
    documents = f"{ROOT}/companies/{company_id}/documents"
    pdf = b"%PDF-1.4 registro mercantil"
    body = {"name": "Registro mercantil", "media_type": "application/pdf", "data": b64encode(pdf).decode()}
    assert call(client, documents, {**body, "data": b64encode(b"<html>").decode()}, auth=admin).json()["code"] == "COMPANY_DOCUMENT_INVALID"
    assert call(client, documents, body, auth=actors["owner"]).status_code == 403
    saved = post(client, documents, body, admin, 201)
    photo = post(client, documents, {"name": "RNC", "media_type": "image", "data": picture()}, admin, 201)
    assert photo["media_type"] == "image/jpeg"
    answer = call(client, f"{documents}/{saved['id']}", method="GET", auth=admin)
    assert answer.content == pdf and answer.headers["content-type"] == "application/pdf" and "attachment" in answer.headers["content-disposition"]

    async def encrypted(db):
        from sqlalchemy.orm import undefer
        row = await db.scalar(select(CompanyDocument).options(undefer(CompanyDocument.encrypted_data)).where(CompanyDocument.id == UUID(saved["id"])))
        return pdf not in row.encrypted_data
    assert run(encrypted)
    assert call(client, f"{documents}/{photo['id']}", method="DELETE", auth=admin).status_code == 204
    assert [row["name"] for row in get(client, f"{ROOT}/companies/{company_id}", admin)["documents"]] == ["Registro mercantil"]


def finished(client, run, slot, checkout_id, booking_id, customer_comment):
    async def finish(db):
        booking = await db.get_one(Booking, UUID(booking_id))
        block = await db.get_one(CalendarBlock, booking.calendar_block_id)
        request = await db.get_one(InspectionRequest, booking.request_id)
        template = InspectionTemplate(service_type_id=UUID(slot["service_type_id"]), version=1, title="Review", fields=[],
                                      required_photos=0, current=True, created_at=now())
        db.add(template)
        await db.flush()
        block.status = "completed"
        db.add(Inspection(booking_id=booking.id, template_id=template.id, service_name="Review", vehicle_class_name="SUV", status="submitted",
                          revision=1, answers={}, started_at=now() - timedelta(minutes=45), submitted_at=now()))
        db.add(InspectionRating(booking_id=booking.id, evaluator_id=block.evaluator_id, stars=1, comment=customer_comment,
                                publish_comment=True, created_at=now()))
        await db.flush()
        from app.modules.payments.services.payment import capture_request
        await capture_request(db, request.id)
        return str(request.id)
    return run(finish)


def test_refund_reviews_sheet_and_report(assigned_visit):
    client, run, actors, slot, reviewers = assigned_visit
    admin = actors["admin"]
    checkout, booking_id, token = accept(client, actors, slot, reviewers)
    request_id = finished(client, run, slot, checkout["id"], booking_id, "Comentario ofensivo")
    evaluator_id = get(client, "/me", token)["id"]

    reviews = ROOT + "/reviews"
    [review] = get(client, reviews, admin)["items"]
    assert review["stars"] == 1 and review["published"] and not review["hidden"] and review["request_id"] == request_id
    provider = get(client, f"{ROOT}/evaluators/{evaluator_id}", admin)
    assert provider["bookings"]["done"] == 1 and provider["rating"] == {"count": 1, "average": 1.0}

    async def shown(db):
        from app.modules.providers.services.public_profile import public_profile
        profile = await public_profile(db, await db.get_one(Provider, UUID(provider["provider_id"])))
        return [row.comment for row in profile.recent_reviews]
    assert run(shown) == ["Comentario ofensivo"]
    assert call(client, f"{reviews}/{booking_id}", {"hidden": True, "reason": "Insultos"}, method="PUT", auth=token).status_code == 403
    assert call(client, f"{reviews}/{booking_id}", {"hidden": True}, method="PUT", auth=admin).status_code == 422
    expect(call(client, f"{reviews}/{booking_id}", {"hidden": True, "reason": "Insultos"}, method="PUT", auth=admin))
    assert get(client, ROOT + "/audit", admin, action="review_hidden", q="ocultó")["items"][0]["reason"] == "Insultos"
    assert run(shown) == [] and get(client, reviews, admin, hidden=True)["total"] == 1
    expect(call(client, f"{reviews}/{booking_id}", {"hidden": False}, method="PUT", auth=admin))
    assert run(shown) == ["Comentario ofensivo"]

    today = now().date()
    period = {"since": str(today - timedelta(days=2)), "until": str(today + timedelta(days=1))}
    report = get(client, ROOT + "/reports", admin, **period)
    [income] = report["income"]
    assert report["done"] == 1 and report["cancelled"] == 0 and income["charged_minor"] > 0 == income["refunded_minor"]
    assert report["minutes"]["inspect"] == 45 and len(income["days"]) == len(report["activity"]) == 4

    path = f"{ROOT}/bookings/{request_id}"
    assert get(client, path + "/options", admin)["payment"]["refundable"]
    for _ in range(2):
        assert post(client, path + "/refund", {"reason": "El informe salió incompleto"}, admin)["status"] == "refunded"
    after = get(client, ROOT + "/reports", admin, **period)["income"][0]
    assert after["refunded_minor"] == income["charged_minor"] and after["platform_minor"] == 0

    book = call(client, f"{ROOT}/reports/file?since={period['since']}&until={period['until']}", method="GET", auth=admin)
    with ZipFile(BytesIO(book.content)) as archive:
        assert archive.testzip() is None and "Terminada" in archive.read("xl/worksheets/sheet2.xml").decode()
        charges = archive.read("xl/worksheets/sheet3.xml").decode()
        assert "Reembolso" in charges and f"<v>-{income['charged_minor'] / 100:.2f}</v>" in charges
    assert call(client, f"{ROOT}/reports?since={today}&until={today - timedelta(days=1)}", method="GET", auth=admin).status_code == 422
    assert call(client, f"{ROOT}/reports/file?since={today}&until={today}", method="GET", auth=actors["customer"]).status_code == 403


def test_the_search_score_comes_from_the_bookings(assigned_visit, monkeypatch):
    client, run, actors, slot, reviewers = assigned_visit
    admin = actors["admin"]
    checkout, booking_id, token = accept(client, actors, slot, reviewers)
    request_id = finished(client, run, slot, checkout["id"], booking_id, "Bien")
    evaluator_id = get(client, "/me", token)["id"]
    path = f"{ROOT}/evaluators/{evaluator_id}"
    sheet = get(client, path, admin)
    score = sheet["score"]
    assert (score["rating"], score["rating_count"], score["accepted"], score["cancelled"], score["completed"]) == (1.0, 1, 1, 0, 1)
    assert score["reputation_bps"] is None and score["fulfillment_bps"] is None and score["experience_bps"] == 5_050

    profile = f"/admin/providers/{sheet['provider_id']}/dispatch-profile"
    assert call(client, profile, {"capabilities": ["lift"], "reputation_bps": 10_000}, method="PUT", auth=admin).status_code == 422
    assert expect(call(client, profile, {"capabilities": ["lift"]}, method="PUT", auth=admin)) == {"capabilities": ["lift"]}

    monkeypatch.setattr(reputation, "MIN_RATINGS", 1)
    monkeypatch.setattr(reputation, "MIN_BOOKINGS", 1)
    score = get(client, path, admin)["score"]
    assert score["capabilities"] == ["lift"] and score["reputation_bps"] == 0 and score["fulfillment_bps"] == 10_000

    def cancelled(kind, minutes, review=None):
        async def change(db):
            request, booking = await db.get_one(InspectionRequest, UUID(request_id)), await db.get_one(Booking, UUID(booking_id))
            request.status, request.cancelled_by_kind, request.cancelled_by = "cancelled", kind, UUID(evaluator_id)
            request.cancelled_at, request.cancellation_review = booking.confirmed_at + timedelta(minutes=minutes), review
        run(change)
        return get(client, path, admin)["score"]["fulfillment_bps"]
    assert cancelled("evaluator", 10) == 0 and cancelled("company", 10) == 0
    assert cancelled("customer", 10) == cancelled("evaluator", 1) == 10_000
    assert cancelled("evaluator", 10, {"excused": False}) == 0 and cancelled("evaluator", 10, {"excused": True}) == 10_000


def test_suspending_needs_a_reason_and_a_rejected_company_a_review(company_offer):
    client, _, _, actors, company_id, _, _, _ = company_offer
    admin = actors["admin"]
    customer = get(client, "/me", actors["customer"])["id"]
    company = f"/admin/companies/{company_id}/status"

    def patch(path, body, status=200):
        return expect(call(client, path, body, method="PATCH", auth=admin), status)
    patch(company, {"status": "suspended"}, 422)
    patch(company, {"status": "suspended", "reason": "  "}, 422)
    patch(company, {"status": "suspended", "reason": " Papeles vencidos "})
    patch(company, {"status": "rejected"})
    assert patch(company, {"status": "suspended", "reason": "Papeles vencidos"}, 409)["code"] == "COMPANY_REVIEW_REQUIRED"
    patch(company, {"status": "approved"})
    patch(f"/admin/users/{customer}/status", {"active": False}, 422)
    patch(f"/admin/users/{customer}/status", {"active": False, "reason": "Cuenta duplicada"})
    reasons = {row["action"]: row["reason"] for row in get(client, ROOT + "/audit", admin, limit=5)["items"]}
    assert reasons["company_suspended"] == "Papeles vencidos" and reasons["account_suspended"] == "Cuenta duplicada"
    assert reasons["company_approved"] is None


def test_paypal_refund_goes_through_the_gateway(assigned_visit, monkeypatch):
    client, run, actors, slot, reviewers = assigned_visit
    checkout, booking_id, _ = accept(client, actors, slot, reviewers)
    request_id = finished(client, run, slot, checkout["id"], booking_id, "Bien")

    async def paid_with_paypal(db):
        payment = await db.get_one(Payment, UUID(checkout["id"]))
        payment.mode = paypal_sandbox.METHOD
        columns = {column.name for column in PayPalSandboxOrder.__table__.columns}
        values = {"quote_id": payment.checkout_id, "order_id": "ORDER1", "approval_url": "https://www.sandbox.paypal.com/checkoutnow?token=ORDER1", "authorization_id": "AUTH1", "capture_id": "CAPTURE1",
                  "usd_minor": 4_000, "dop_per_usd": 60, "created_at": now()}
        db.add(PayPalSandboxOrder(**{key: value for key, value in values.items() if key in columns}))
    run(paid_with_paypal)
    calls, answer = [], {"status": "FAILED"}

    async def request(method, path, **options):
        calls.append((method, path, options.get("operation")))
        return answer
    monkeypatch.setattr(paypal_sandbox.gateway, "request", request)
    path = f"{ROOT}/bookings/{request_id}/refund"
    assert call(client, path, {"reason": "Cobro doble"}, auth=actors["admin"]).json()["code"] == "PAYPAL_REFUND_UNCONFIRMED"
    answer["status"] = "COMPLETED"
    for _ in range(2):
        assert post(client, path, {"reason": "Cobro doble"}, actors["admin"])["status"] == "refunded"
    assert calls == [("POST", "/v2/payments/captures/CAPTURE1/refund", "refund")] * 2


def test_announcements_texts_and_lost_emails(assigned_visit, monkeypatch):
    client, run, actors, _, reviewers = assigned_visit
    admin, token = actors["admin"], next(iter(reviewers.values()))
    path = ROOT + "/messages"
    body = {"id": str(uuid4()), "title": "Cerramos el lunes", "body": "El lunes no habrá citas por ser feriado.", "audience": "evaluators"}
    assert call(client, path, body, auth=admin).json()["code"] == "MESSAGE_CHANNEL_UNAVAILABLE"
    monkeypatch.setenv("EXPO_PUSH_ENABLED", "true")
    get_settings.cache_clear()
    assert call(client, f"/me/push-devices/{uuid4()}", {"token": "ExpoPushToken[announcement]"}, method="PUT", auth=token).status_code == 204
    reach = get(client, path + "/audience", admin, audience="evaluators")
    assert reach["devices"] == 1 and reach["people"] >= len(reviewers) and reach["push_enabled"]
    assert get(client, path + "/audience", admin, audience="companies")["devices"] == 0
    assert call(client, path, body, auth=token).status_code == 403
    sent = post(client, path, {**body, "email": True}, admin, 201)
    assert sent["devices"] == 1 and sent["emails"] == reach["people"]
    assert post(client, path, {**body, "email": True}, admin, 201)["id"] == sent["id"] and get(client, path, admin)["total"] == 1

    texts = path + "/texts"
    assert call(client, texts + "/unknown", {"title": "Hola", "body": "Hola"}, method="PUT", auth=admin).status_code == 404
    assert expect(call(client, texts + "/report", {"title": "Listo tu informe", "body": "Ábrelo cuando quieras."}, method="PUT", auth=admin))["edited"]
    outbound = []

    async def deliver(db):
        from app.modules.notifications.services.push import enqueue_push
        assert await db.scalar(select(func.count()).select_from(PushDelivery)) == 1
        user_id = await db.scalar(select(PushDelivery.user_id))
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: (
            outbound.append(json.loads(request.content)), httpx.Response(200, json={"data": {"status": "ok", "id": "t"}}))[1])) as transport:
            assert await deliver_one(db, transport)
            await enqueue_push(db, {user_id}, "report", uuid4())
            await db.flush()
            assert await deliver_one(db, transport)
        await db.execute(update(EmailOutbox).where(EmailOutbox.subject == body["title"]).values(encrypted_body=None, attempts=12))
    run(deliver)
    assert [(item["title"], item["body"]) for item in outbound] == [(body["title"], body["body"]), ("Listo tu informe", "Ábrelo cuando quieras.")]
    restored = expect(call(client, texts + "/report", method="DELETE", auth=admin))
    assert not restored["edited"] and restored["title"] == restored["default_title"]
    lost = get(client, path + "/emails", admin)
    assert lost["total"] == reach["people"] and lost["items"][0]["attempts"] == 12 and "body" not in json.dumps(lost)


def test_login_still_reaches_people_while_an_announcement_goes_out(assigned_visit):
    """Announcements are spread in time, so a code asked for now leaves before most of them."""
    client, run, actors, _, reviewers = assigned_visit
    post(client, ROOT + "/messages", {"id": str(uuid4()), "title": "Novedades", "body": "Hay una versión nueva.", "audience": "everyone",
                                      "push": False, "email": True}, actors["admin"], 201)

    async def times(db):
        return list(await db.scalars(select(EmailOutbox.next_attempt_at).where(EmailOutbox.subject == "Novedades").order_by(EmailOutbox.next_attempt_at)))
    moments = run(times)
    assert len(moments) > 2 and moments[-1] - moments[0] >= timedelta(seconds=len(moments) - 1)
