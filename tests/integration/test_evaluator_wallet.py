from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from urllib.parse import urlencode
from uuid import UUID, uuid4

from sqlalchemy import select, update

from app.core.security import now, read_access_token
from app.modules.bookings.models.booking import Booking
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.checkout.models.checkout import Checkout, CheckoutQuote
from app.modules.inspections.models.inspection import Inspection, InspectionTemplate
from app.modules.payments.models.payment import Payment
from app.modules.payments.models.withdrawal import WithdrawalAllocation
from app.modules.payments.services.payment import capture_request
from app.modules.pricing.models.rate import Quote
from app.modules.providers.models.provider import Provider
from app.modules.requests.models.inspection_request import InspectionRequest
from app.roles.evaluator import service
from app.roles.evaluator.schemas import DrivingRoute
from app.roles.evaluator.wallet import rounded_fee
from tests.integration import test_checkout as checkout
from tests.integration.test_authentication import call
from tests.integration.test_catalog_pricing import expect

pytestmark = checkout.pytestmark
runtime = checkout.runtime
marketplace = checkout.marketplace
dispatch_market = checkout.dispatch_market
live_home_market = checkout.live_home_market
simulator = checkout.simulator


def copy_fields(row, *excluded):
    return {column.name: getattr(row, column.name) for column in row.__table__.columns if column.name not in excluded}


def test_wallet_withdrawal_is_private_atomic_and_deducts_the_fee_per_completed_inspection(live_home_market, monkeypatch):
    client, run, actors, slot, reviewers = live_home_market
    token, other, *_ = reviewers.values()
    evaluator, _ = read_access_token(token)
    root = "/evaluator/wallet"
    assert call(client, root, auth=actors["customer"], method="GET").status_code == 403

    async def route(origin, destination):
        return DrivingRoute(provider="mapbox", distance_meters=3_500, duration_seconds=600,
                            coordinates=[(origin.longitude, origin.latitude), (destination.longitude, destination.latitude)])

    monkeypatch.setattr(service, "shortest_driving_route", route)
    expect(call(client, "/evaluator/search/start", checkout.LOCATION, auth=token))
    initial = checkout.open_home_checkout(client, slot, actors["customer"])
    state = expect(call(client, "/evaluator/search", auth=token, method="GET"))
    item, = state["requests"]
    accepted = expect(call(client, f'/evaluator/requests/{item["id"]}/accept',
                           {"search_id": state["search_id"]}, auth=token))
    expect(call(client, f'/checkouts/{initial["id"]}/accept-evaluator', auth=actors["customer"]))

    async def seed(db, count):
        initial_checkout = await db.get(Checkout, UUID(initial["id"]))
        checkout_quote = await db.get(CheckoutQuote, initial_checkout.id)
        request = await db.get(InspectionRequest, initial_checkout.request_id)
        quote = await db.get(Quote, request.quote_id)
        provider = await db.scalar(select(Provider.id).where(Provider.evaluator_id == evaluator))
        template = await db.scalar(select(InspectionTemplate).where(InspectionTemplate.service_type_id == UUID(slot["service_type_id"])))
        if template is None:
            template = InspectionTemplate(service_type_id=UUID(slot["service_type_id"]), version=1, title="Review",
                                          fields=[], required_photos=0, current=True, created_at=now())
            db.add(template)
            await db.flush()
        for offset in range(count):
            start = now() - timedelta(days=offset + count + 10)
            old_quote = Quote(**copy_fields(quote, "id"))
            block = CalendarBlock(evaluator_id=evaluator, starts_at=start, ends_at=start + timedelta(hours=1),
                                  status="completed", source="booking")
            db.add_all([old_quote, block])
            await db.flush()
            request = InspectionRequest(quote_id=old_quote.id, provider_name="Inspector", status="confirmed", created_at=start)
            simulated_quote = CheckoutQuote(**copy_fields(checkout_quote, "id"))
            db.add_all([request, simulated_quote])
            await db.flush()
            booking = Booking(request_id=request.id, calendar_block_id=block.id, evaluator_name="Inspector", confirmed_at=start)
            simulated_checkout = Checkout(id=simulated_quote.id, request_id=request.id, status="assigned", deadline=start, created_at=start)
            db.add_all([booking, simulated_checkout])
            await db.flush()
            db.add_all([
                Inspection(booking_id=booking.id, template_id=template.id, service_name="Review", vehicle_class_name="SUV",
                           status="submitted", revision=1, answers={}, started_at=start, submitted_at=start + timedelta(minutes=10)),
                Payment(checkout_id=simulated_checkout.id, status="authorized", currency=checkout_quote.price["currency"],
                        provider_id=provider, amount_minor=checkout_quote.price["total_minor"], captured_minor=0,
                        authorized_at=start, reconciled_at=now()),
            ])
            await db.flush()
            await capture_request(db, request.id)
        return provider

    provider_id = run(lambda db: seed(db, 14))
    account = {"id": str(uuid4()), "bank": "Banco Test", "holder": "Titular Test", "account_type": "savings", "last4": "0042"}
    second = {**account, "id": str(uuid4()), "bank": "Segundo Banco", "last4": "8080"}
    for data in (account, account, second):
        assert expect(call(client, root + "/accounts", data, method="PUT", auth=token)) == data
    assert expect(call(client, root + "/accounts", method="GET", auth=token)) == [account, second]
    assert expect(call(client, root + "/accounts", method="GET", auth=other)) == []
    prior = expect(call(client, root, method="GET", auth=token))
    assert prior["completed_evaluations"] == 14 and prior["available_minor"] > 0
    quote_path = root + "/withdrawals/quote"
    form = {"account_id": account["id"], "amount_minor": prior["available_minor"] // 2 + 101}
    assert call(client, quote_path, form, auth=other).json()["code"] == "PAYOUT_ACCOUNT_NOT_FOUND"
    assert call(client, quote_path, form, auth=token).json()["code"] == "WITHDRAWAL_EVALUATIONS_REQUIRED"

    run(lambda db: seed(db, 1))
    before = expect(call(client, root, method="GET", auth=token))
    assert before["completed_evaluations"] == 15
    form["amount_minor"] = before["available_minor"] // 2 + 101
    preview = expect(call(client, quote_path, form, auth=token))
    args = {**form, "expected_fee_minor": preview["fee_minor"]}
    endpoint = root + "/withdrawals"
    assert call(client, endpoint, {**args, "id": str(uuid4()), "expected_fee_minor": 0},
                auth=token).json()["code"] == "WITHDRAWAL_QUOTE_CHANGED"
    requests = [{**args, "id": str(uuid4())} for _ in range(2)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda data: call(client, endpoint, data, auth=token), requests))
    assert sorted(response.status_code for response in responses) == [200, 409]
    winner = next(response.json() for response in responses if response.status_code == 200)
    assert winner["last4"] == "0042" and winner["net_minor"] == form["amount_minor"] - preview["fee_minor"]
    assert call(client, root + "/accounts/" + account["id"], method="DELETE", auth=token).status_code == 204
    assert expect(call(client, endpoint, {**args, "id": winner["id"]}, auth=token)) == winner
    after = expect(call(client, root, method="GET", auth=token))
    assert after["available_minor"] == before["available_minor"] - form["amount_minor"]

    async def verify_allocations(db):
        entries = (await db.scalars(select(WithdrawalAllocation).where(
            WithdrawalAllocation.withdrawal_id == UUID(winner["id"]),
        ))).all()
        assert len(entries) > 1
        assert sum(entry.gross_minor for entry in entries) == form["amount_minor"]
        assert sum(rounded_fee(entry.gross_minor) for entry in entries) == preview["fee_minor"]
        await db.execute(update(Payment).where(Payment.provider_id == provider_id).values(reconciled_at=now()))

    run(verify_allocations)
    history = expect(call(client, root + "/transactions?limit=1", method="GET", auth=token))
    assert history["items"][0]["kind"] == "withdrawal" and history["items"][0]["amount_minor"] == -form["amount_minor"]
    cursor = history["next_cursor"]
    query = urlencode({"before_at": cursor["at"], "before_id": cursor["id"]})
    assert expect(call(client, root + "/transactions?" + query, method="GET", auth=token))["items"][0]["kind"] == "capture"
    settled = expect(call(client, f"/admin/providers/{provider_id}/simulated-settlements/DOP", auth=actors["admin"]), 201)
    assert settled["amount_minor"] == after["available_minor"]
    assert expect(call(client, root, method="GET", auth=token))["available_minor"] == 0
    assert accepted["booking_id"]
