from datetime import timedelta
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text, update

from app.core.security import now
from app.modules.bookings.models.booking import Booking
from app.modules.checkout.models.checkout import CheckoutQuote
from app.modules.companies.services.team_pay import salary, share
from app.modules.companies.models.team_pay import TeamPayTerms
from app.modules.ledger.models.entry import PaymentEntry
from app.modules.memberships.permissions import PERMISSIONS
from app.modules.providers.models.provider import Provider
from app.modules.requests.schemas.inspection_request import CompanyPayment
from app.modules.rewards.models.reward import Coupon, VehicleListing
from app.modules.vehicles.models.vehicle import VehicleModel
from tests.integration import test_checkout as checkout
from tests.integration.test_authentication import call
from tests.integration.test_catalog_pricing import expect
from tests.integration.test_company_workspace import assigned, deliver, get

pytestmark = checkout.pytestmark
runtime = checkout.runtime
marketplace = checkout.marketplace
company_offer = checkout.company_offer
simulator = checkout.simulator


async def protect_quotes(db):
    """The rule of the real database: these tests create the tables without the migrations."""
    spec = spec_from_file_location("team_and_rewards", Path(__file__).parents[2] / "alembic/versions/0062_team_and_rewards.py")
    migration = module_from_spec(spec)
    spec.loader.exec_module(migration)
    await (await db.connection()).exec_driver_sql(migration.quote_rule(migration.COUPON))
    await db.execute(text("CREATE OR REPLACE TRIGGER checkout_quotes_immutable BEFORE UPDATE OR DELETE ON checkout_quotes "
                          "FOR EACH ROW EXECUTE FUNCTION allow_checkout_quote_policy_updates()"))


def booked_quote(client, run, actors, local, **vehicle):
    """A customer's direct quote with that company, still without paying."""
    async def market_id(db):
        return str((await db.get(Provider, UUID(local["provider_id"]))).market_id)

    slot = {**local, "market_id": run(market_id)}
    checkout.publish(client, actors, slot, "center")
    options = {key: value for key, value in slot.items() if key not in {"center_id", "provider_id"}}
    [choice] = expect(call(client, "/checkout-search", {**options, **vehicle, "timing": "scheduled", "location": checkout.LOCATION,
                                                        "channel": "direct", "company_only": True}, auth=actors["customer"]))["options"]
    return expect(call(client, "/checkout-quotes", {**choice["quote_input"], **vehicle}, auth=actors["customer"]), 201)


def pay_and_deliver(client, ids, actors, company_id, local, quote, monkeypatch):
    paid = expect(checkout.confirm(client, quote["id"], actors["customer"]), 201)
    booking = expect(call(client, f"/companies/{company_id}/inspection-requests/{paid['request_id']}/assign",
                          {"evaluator_id": str(ids["team"])}, auth=actors["owner"]), 201)
    deliver(client, actors, booking, local, monkeypatch)
    return paid, booking


def code(response):
    return response.status_code, response.json().get("code")


def test_each_person_only_opens_what_the_owner_allows(company_offer):
    client, _, ids, actors, company_id, local, _, rates = company_offer
    owner, person, root = actors["owner"], actors["team"], f"/companies/{company_id}"
    path = f"{root}/members/{ids['team']}/permissions"
    request, booking = assigned(client, ids, actors, company_id, local)
    own = lambda: next(row for row in get(client, root + "/members", owner) if row["user_id"] == str(ids["team"]))
    assert own()["permissions"] == [] and get(client, root, person)["permissions"] == []
    assert get(client, root, owner)["permissions"] == list(PERMISSIONS)
    assert code(call(client, path, {"permissions": ["view"]}, method="PUT", auth=person))[0] == 403
    saved = expect(call(client, path, {"permissions": ["reviews", "view"]}, method="PUT", auth=owner))
    assert saved["permissions"] == ["view", "reviews"] == own()["permissions"]
    [membership] = get(client, "/me", person)["memberships"]
    assert membership["role"] == "EVALUATOR" and membership["permissions"] == ["view", "reviews"]

    listed = get(client, f"{root}/inspection-requests", person)
    assert [row["id"] for row in listed] == [request["id"]] and listed[0]["income_minor"] is None
    summary = get(client, root + "/summary", person)
    assert summary["income_this_week_minor"] == 0 and summary["income_by_day_minor"] == [0] * 7
    get(client, root + "/calendar", person)
    refused = (403, "COMPANY_PERMISSION_REQUIRED")
    for endpoint in ("conversations", "balance", "report", "payments", "team-pay", "public-page"):
        assert code(call(client, f"{root}/{endpoint}", method="GET", auth=person)) == refused
    assert code(call(client, f"{root}/inspection-requests/{request['id']}/cancel", {"reason": "No podemos ir"}, auth=person)) == refused
    assert code(call(client, f"{root}/evaluators/{ids['busy']}/schedule", {"hours": []}, method="PUT", auth=person)) == refused
    assert code(call(client, f"{rates}/center", {"base_minor": 190_000}, method="PUT", auth=person))[0] == 403
    assert code(call(client, f"{root}/invitations", {"email": "x@example.com", "role": "ADMIN"}, auth=person)) == refused
    # Money never leaves without the owner, whatever the person was given.
    expect(call(client, path, {"permissions": list(PERMISSIONS)}, method="PUT", auth=owner))
    account = {"bank": "Banco Popular", "holder": "Taller", "account_type": "checking", "last4": "4821"}
    assert code(call(client, root + "/payout-account", account, method="PUT", auth=person)) == (403, "OWNER_REQUIRED")
    assert code(call(client, path, {"permissions": []}, method="PUT", auth=person)) == (403, "OWNER_REQUIRED")
    assert code(call(client, f"{root}/members/{ids['owner']}/permissions", {"permissions": []}, method="PUT", auth=owner))[0] == 403
    get(client, root + "/conversations", person)
    expect(call(client, f"{rates}/center", {"base_minor": 190_000}, method="PUT", auth=person))
    assert booking["id"]


def test_setup_shows_what_a_new_company_is_missing(company_offer):
    client, _, _, actors, company_id, *_ = company_offer
    owner, root = actors["owner"], f"/companies/{company_id}"
    setup = get(client, root + "/setup", owner)
    assert setup == {"prices": 2, "lowest_minor": 210_000, "currency": "DOP", "zone_km": 12, "center_address": setup["center_address"],
                     "home_only": False, "bank": False} and setup["center_address"]
    assert expect(call(client, root + "/setup", {"home_only": True}, method="PUT", auth=owner))["home_only"]
    assert call(client, root + "/setup", method="GET", auth=actors["team"]).status_code == 403


def test_coupon_tip_and_team_pay(company_offer, monkeypatch):
    client, run, ids, actors, company_id, local, _, _ = company_offer
    owner, admin, customer, friend, root = actors["owner"], actors["admin"], actors["customer"], actors["outsider"], f"/companies/{company_id}"
    invitation = get(client, "/me/invitation", friend)
    assert invitation["friends"] == [] and invitation["code"] == get(client, "/me/invitation", friend)["code"]
    add = lambda value, auth=customer: call(client, "/me/coupons", {"code": value}, auth=auth)
    assert code(add("NOEXISTE")) == (404, "COUPON_CODE_UNKNOWN")
    assert code(add(invitation["code"], friend)) == (409, "COUPON_CODE_OWN")
    [coupon] = expect(add(invitation["code"].lower()))
    assert (coupon["kind"], coupon["amount_minor"], coupon["status"]) == ("welcome", 30_000, "available")
    assert code(add(invitation["code"])) == (409, "COUPON_CODE_USED")
    assert code(add(get(client, "/me/invitation", customer)["code"], friend)) == (409, "COUPON_CODE_OWN")

    run(protect_quotes)
    quote = booked_quote(client, run, actors, local)
    path = f"/checkout-quotes/{quote['id']}/coupon"
    choose = lambda value, auth=customer: call(client, path, {"coupon_id": value}, method="PUT", auth=auth)
    assert choose(coupon["id"], friend).status_code == 404
    assert code(choose(str(uuid4()))) == (409, "COUPON_UNAVAILABLE")
    for _ in range(2):
        price = expect(choose(coupon["id"]))["price"]
        assert (price["total_minor"], price["coupon_minor"], price["tax_minor"]) == (192_000, 30_000, quote["price"]["tax_minor"])
    assert expect(choose(None))["price"] == quote["price"]
    expect(choose(coupon["id"]))

    async def expire(db, days):
        await db.execute(update(Coupon).values(expires_at=now() + timedelta(days=days)))
    run(lambda db: expire(db, -1))
    assert code(checkout.confirm(client, quote["id"], customer)) == (409, "COUPON_UNAVAILABLE")
    run(lambda db: expire(db, 9))
    paid, booking = pay_and_deliver(client, ids, actors, company_id, local, quote, monkeypatch)
    assert code(choose(None)) == (409, "COUPON_PAYMENT_STARTED")
    payment = get(client, f"/admin/simulated-payments/{paid['id']}", admin)
    capture = next(row for row in payment["entries"] if row["kind"] == "capture")
    assert payment["captured_minor"] == capture["amount_minor"] == 192_000
    income = capture["provider_minor"]
    assert income == 178_500
    [used] = get(client, "/me/coupons", customer)
    assert used["status"] == "used" and used["used_at"]
    earned = get(client, "/me/invitation", friend)
    assert earned["earned_this_year"] == 1 and earned["friends"][0]["earned"] and earned["friends"][0]["completed_at"]
    assert [(row["kind"], row["friend_name"]) for row in get(client, "/me/coupons", friend)] == [("friend", "customer")]
    assert get(client, f"/bookings/{booking['id']}/journey", customer)["total_minor"] == 192_000

    tip = f"/bookings/{booking['id']}/tip"
    assert get(client, tip, customer)["available"] and call(client, tip, method="GET", auth=friend).status_code == 404
    give = lambda amount: call(client, tip, {"amount_minor": amount}, method="PUT", auth=customer)
    assert give(10).status_code == 422
    for _ in range(2):
        sent = expect(give(20_000))
        assert sent["amount_minor"] == 20_000 and not sent["available"]
    assert code(give(30_000)) == (409, "TIP_ALREADY_SENT")
    movements = get(client, f"/me/activity-checkouts/{paid['id']}/payment", customer)["movements"]
    assert [(row["kind"], row["amount_minor"]) for row in movements][0] == ("tip", 20_000)
    balance = get(client, root + "/balance", owner)
    assert balance["available_minor"] + balance["in_review_minor"] == income + 20_000
    assert {row["kind"] for row in balance["movements"]} == {"evaluation", "tip"}

    pay = lambda: get(client, root + "/team-pay", owner)
    person = lambda: next(row for row in pay()["people"] if row["id"] == str(ids["team"]))
    first = person()
    assert (first["terms"], first["evaluations"], first["charged_minor"], first["share_minor"], first["tips_minor"]) == (None, 1, income, 0, 20_000)
    terms = f"{root}/evaluators/{ids['team']}/pay-terms"
    assert call(client, terms, {"kind": "percent", "amount_minor": 10}, method="PUT", auth=owner).status_code == 422
    assert call(client, terms, {"kind": "percent", "percent": 40}, method="PUT", auth=actors["team"]).status_code == 403
    assert call(client, terms, {"kind": "percent", "percent": 40}, method="PUT", auth=owner).status_code == 204
    # Later terms do not touch what was already done.
    assert call(client, terms, {"kind": "visit", "amount_minor": 90_000}, method="PUT", auth=owner).status_code == 204
    due = person()
    assert due["terms"]["kind"] == "visit" and due["share_minor"] == income * 40 // 100
    total, month = due["share_minor"] + 20_000, pay()["month"] + "-01"
    record = {"id": str(uuid4()), "month": month, "method": "transfer", "expected_minor": total}
    write = lambda **change: call(client, f"{root}/evaluators/{ids['team']}/payments", {**record, **change}, auth=owner)
    assert code(write(expected_minor=total - 1)) == (409, "TEAM_PAYMENT_CHANGED")
    assert write().status_code == write().status_code == 204
    assert person()["paid_minor"] == total and len(person()["payments"]) == 1
    assert code(write(id=str(uuid4()))) == (409, "TEAM_PAYMENT_CHANGED")
    report = get(client, "/me/evaluator/report", actors["team"])
    last = report["months"][-1]
    assert len(report["months"]) == 6 and (last["income_minor"], last["tips_minor"], last["jobs"]) == (due["share_minor"], 20_000, 1)
    assert [(row["name"], row["jobs"]) for row in last["vehicles"]] == [("Sedán", 1)]
    for _ in range(2):
        assert call(client, f"{root}/team-payments/{record['id']}", method="DELETE", auth=owner).status_code == 204
    assert person()["paid_minor"] == 0

    expect(call(client, f"/admin/simulated-payments/{paid['id']}/refund", auth=admin))
    after = get(client, root + "/balance", owner)
    assert after["available_minor"] == after["in_review_minor"] == 0
    refunded = person()
    assert (refunded["share_minor"], refunded["tips_minor"], refunded["charged_minor"]) == (0, 0, 0)

    async def balanced(db):
        return sum(await db.scalars(select(PaymentEntry.processor_minor).where(PaymentEntry.checkout_id == UUID(paid["id"]))))
    assert run(balanced) == 0


def test_tip_pays_no_withdrawal_fee(company_offer, monkeypatch):
    client, run, ids, actors, company_id, local, _, _ = company_offer
    owner, root = actors["owner"], f"/companies/{company_id}"
    quote = booked_quote(client, run, actors, local)
    paid, booking = pay_and_deliver(client, ids, actors, company_id, local, quote, monkeypatch)
    expect(call(client, f"/bookings/{booking['id']}/tip", {"amount_minor": 50_000}, method="PUT", auth=actors["customer"]))
    expect(call(client, f"/admin/simulated-payments/{paid['id']}/reconcile", {
        "reference": get(client, f"/admin/simulated-payments/{paid['id']}", actors["admin"])["reference"], "currency": "DOP", "captured_minor": 222_000},
        auth=actors["admin"]))

    async def prepare(db):
        from app.modules.payments.models.payment import Payment
        from app.modules.platform.settings import PayoutCriteria, save_setting
        await db.execute(update(Payment).values(reconciled_at=now() - timedelta(days=60)))
        await save_setting(db, "criteria:payout", PayoutCriteria(company_fee_bps=1_000, minimum_dop_minor=1).model_dump())
    run(prepare)
    account = expect(call(client, root + "/payout-account", {"bank": "Banco Popular", "holder": "Taller", "account_type": "checking", "last4": "4821"},
                          method="PUT", auth=owner))
    ask = lambda amount, fee: call(client, root + "/withdrawals", {"id": str(uuid4()), "account_id": account["id"], "amount_minor": amount,
                                                                  "expected_fee_minor": fee}, auth=owner)
    expect(ask(50_000, 0))
    expect(ask(100_000, 10_000))


def test_evaluator_reviews_and_conversations(company_offer, monkeypatch):
    client, run, ids, actors, company_id, local, _, _ = company_offer
    customer, team = actors["customer"], actors["team"]
    _, booking = assigned(client, ids, actors, company_id, local)
    [talk] = get(client, "/me/evaluator/conversations", team)
    assert (talk["booking_id"], talk["open"], talk["last_body"], talk["unread"]) == (booking["id"], True, None, 0)
    expect(call(client, f"/bookings/{booking['id']}/messages", {"body": "Nivel 2"}, auth=customer), 201)
    [talk] = get(client, "/me/evaluator/conversations", team)
    assert talk["unread"] == 1 and talk["last_body"] == "Nivel 2" and not talk["last_mine"]
    assert get(client, "/me/evaluator/conversations", actors["independent"]) == []
    assert call(client, "/me/evaluator/conversations", method="GET", auth=customer).status_code == 403
    deliver(client, actors, booking, local, monkeypatch)
    assert not get(client, "/me/evaluator/conversations", team)[0]["open"]

    empty = get(client, "/me/evaluator/reviews", team)
    assert empty["count"] == 0 and empty["average"] is None and empty["reviews"] == []
    expect(call(client, f"/bookings/{booking['id']}/inspection-rating", {"stars": 3, "comment": "Llegó tarde.", "publish_comment": True},
                auth=customer, method="PUT"), 201)
    page = get(client, "/me/evaluator/reviews", team)
    [review] = page["reviews"]
    assert page["by_stars"] == [0, 0, 1, 0, 0] and page["average"] == 3 and page["latest_comment"] == "Llegó tarde." and not page["more"]
    # The company answers for its own jobs.
    assert review["company"] and not review["can_reply"] and page["unanswered"] == 0
    reply = f"/me/evaluator/reviews/{booking['id']}/reply"
    assert code(call(client, reply, {"reply": "Perdona."}, method="PUT", auth=team)) == (403, "REVIEW_BELONGS_TO_COMPANY")
    assert call(client, reply, {"reply": "Perdona."}, method="PUT", auth=actors["independent"]).status_code == 404

    async def make_independent(db):
        from app.modules.requests.models.inspection_request import InspectionRequest
        await db.execute(update(InspectionRequest).values(company_id=None))
    run(make_independent)
    assert get(client, "/me/evaluator/reviews?show=unanswered", team)["reviews"][0]["can_reply"]
    assert call(client, reply, {"reply": "Perdona la espera."}, method="PUT", auth=team).status_code == 204
    after = get(client, "/me/evaluator/reviews?show=low", team)
    assert after["unanswered"] == 0 and after["reviews"][0]["reply"] == "Perdona la espera."
    assert get(client, "/me/evaluator/reviews?show=unanswered", team)["reviews"] == []
    assert get(client, f"/me/evaluator/reviews?before={booking['id']}", team)["reviews"] == []


def test_market_price_needs_enough_listings(company_offer, monkeypatch):
    client, run, ids, actors, company_id, local, _, _ = company_offer
    model = uuid4()

    async def catalog(db):
        db.add(VehicleModel(id=model, make="Honda", model="CR-V", category_code="suv", priority=0, search_text="honda cr-v", photo_key=None))
    run(catalog)
    quote = booked_quote(client, run, actors, local)
    _, booking = pay_and_deliver(client, ids, actors, company_id, local, quote, monkeypatch)

    async def choose_vehicle(db):
        row = await db.get_one(CheckoutQuote, UUID(quote["id"]))
        row.details = {**row.details, "vehicle_model_id": str(model), "vehicle_year": 2019}
        assert await db.get(Booking, UUID(booking["id"]))
    run(choose_vehicle)
    inspection = get(client, f"/bookings/{booking['id']}/inspection", actors["customer"])["id"]
    path = f"/inspections/{inspection}/vehicle-market"
    fresh = get(client, path, actors["customer"])
    assert fresh["market"] is None and fresh["asking_minor"] is None and fresh["currency"] == "DOP" and fresh["repairs"] == []
    assert call(client, path, method="GET", auth=actors["outsider"]).status_code == 404

    async def listings(db):
        for index in range(5):
            db.add(VehicleListing(vehicle_model_id=model, year=2018 + index % 3, price_minor=(1_300_000 + 40_000 * index) * 100, currency="DOP", observed_at=now()))
        db.add(VehicleListing(vehicle_model_id=model, year=2012, price_minor=100, currency="DOP", observed_at=now()))
    run(listings)
    asked = expect(call(client, path, {"asking_minor": 900_000_000}, method="PUT", auth=actors["customer"]))
    assert asked["asking_minor"] == 900_000_000
    # What this customer is asked does not move the range.
    assert asked["market"] == {"low_minor": 131_600_000, "usual_minor": 138_000_000, "high_minor": 144_400_000, "listings": 5}


@pytest.mark.parametrize(("kind", "value", "line", "amount", "expected"), [
    ("percent", 45, "evaluation", 333, 150), ("percent", 45, "refund", -333, -150), ("percent", 45, "cancellation", 200, 0),
    ("visit", 900, "evaluation", 5_000, 900), ("visit", 900, "refund", -5_000, -900), ("visit", 900, "cancellation", 200, 0),
    ("salary", 9_000, "evaluation", 5_000, 0),
])
def test_share_of_each_line(kind, value, line, amount, expected):
    terms = TeamPayTerms(kind=kind, percent=value if kind == "percent" else None, amount_minor=None if kind == "percent" else value, cancellations=False,
                         created_at=now())
    payment = CompanyPayment.model_construct(kind=line, amount_minor=amount, paid_at=now(), charged_at=None, was_cancelled=line == "cancellation")
    assert share(payment, [terms]) == expected


def test_salary_counts_once_for_each_month_since_it_was_agreed():
    agreed = now() - timedelta(days=40)
    history = [TeamPayTerms(kind="salary", amount_minor=9_000, created_at=agreed)]
    day = timedelta(days=1)
    assert salary(history, agreed - day, agreed + day) == 9_000
    assert salary(history, agreed - 9 * day, agreed - day) == 0
    assert salary(history, now() + day, now() + 30 * day) == 0
