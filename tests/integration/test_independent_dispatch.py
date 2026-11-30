from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, update

from app.core.security import hash_password, now
from app.integrations.maps import client as maps
from app.modules.availability.models.availability import Availability
from app.modules.centers.models.center import Center, CenterService
from app.modules.dispatch.models.invitation import DispatchInvitation
from app.modules.dispatch.services.invitation import run_dispatch_round
from app.modules.eligibility.models.coverage import HomeCoverage
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.pricing.models.rate import ProviderRate, RateVersion
from app.modules.proposals.models.proposal import Proposal
from app.modules.providers.models.provider import Provider
from app.modules.requests.models.independent import IndependentRequest
from app.modules.users.models.user import User, UserRole
from tests.integration import test_catalog_pricing as catalog_test
from tests.integration.test_authentication import PASSWORD, call, login
from tests.integration.test_catalog_pricing import HOURS, expect

pytestmark = catalog_test.pytestmark
runtime = catalog_test.runtime
marketplace = catalog_test.marketplace


@pytest.fixture
def dispatch_market(marketplace, monkeypatch):
    client, run, _, actors, market, service, sedan, _, starts = marketplace
    reviewers = {f"reviewer-{index}": uuid4() for index in range(7)}

    async def seed(db):
        encoded = await hash_password(PASSWORD)
        for handle, user_id in reviewers.items():
            db.add(User(id=user_id, email=f"{handle}@example.com", full_name=handle, password_hash=encoded,
                        email_verified_at=now(), active=True))
        await db.flush()
        for user_id in reviewers.values():
            db.add(UserRole(user_id=user_id, role="EVALUATOR", status="active"))
            db.add(EvaluatorProfile(user_id=user_id, status="approved"))
        await db.flush()
        for index, (handle, user_id) in enumerate(reviewers.items()):
            shop = Provider(id=uuid4(), evaluator_id=user_id, market_id=UUID(market),
                            display_name=handle, active=True)
            db.add(shop)
            db.add(Availability(evaluator_id=user_id, hours=HOURS))
            await db.flush()
            center = Center(id=uuid4(), provider_id=shop.id, name="Local", address="Dirección de prueba",
                            latitude=18.48, longitude=-69.92, capacity=1, hours=HOURS, active=True)
            db.add(center)
            db.add(HomeCoverage(provider_id=shop.id, latitude=18.48, longitude=-69.92, max_drive_meters=12_000))
            rates = []
            for modality in ("home", "center"):
                rate = ProviderRate(id=uuid4(), provider_id=shop.id, service_type_id=UUID(service),
                                    vehicle_class_id=UUID(sedan), modality=modality, current_version=1)
                db.add(rate)
                rates.append(rate)
            await db.flush()
            db.add(CenterService(center_id=center.id, service_type_id=UUID(service)))
            db.add_all(RateVersion(rate_id=rate.id, version=1, base_minor=200_000 + 1_000 * index,
                                   duration_minutes=60, active=True, created_at=now()) for rate in rates)
    run(seed)
    reviewers = {handle: login(client, f"{handle}@example.com")["access_token"] for handle in reviewers}

    async def distance(*_):
        return 3_500
    monkeypatch.setattr(maps, "driving_distance", distance)
    slot = {"market_id": market, "service_type_id": service, "vehicle_class_id": sedan,
            "starts_at": starts.isoformat()}
    return client, run, actors, slot, reviewers


def invitations(client, reviewers):
    results = {}
    for handle, token in reviewers.items():
        rows = expect(call(client, "/me/dispatch-invitations", method="GET", auth=token))
        if rows:
            assert len(rows) == 1
            results[handle] = rows[0]
    return results


def preview(client, reviewer, invitation_id):
    return expect(call(client, f"/dispatch-invitations/{invitation_id}/preview", auth=reviewer))


def test_five_proposals_replacement_private_scope_and_selection(dispatch_market):
    client, run, actors, slot, reviewers = dispatch_market
    customer, outsider = actors["customer"], actors["outsider"]
    payload = {**slot, "modality": "center"}
    key = {"Idempotency-Key": "dispatch-first-attempt"}
    request = expect(call(client, "/independent-requests", payload, auth=customer, extra=key), 201)
    assert expect(call(client, "/independent-requests", payload, auth=customer, extra=key)) == request
    assert call(client, "/independent-requests", {**payload, "modality": "home",
                "destination": {"latitude": 18.49, "longitude": -69.93}}, auth=customer, extra=key).status_code == 409
    assert expect(call(client, f"/independent-requests?before={request['id']}", method="GET", auth=customer)) == []
    endpoint = f"/independent-requests/{request['id']}/proposals"
    assert call(client, endpoint, method="GET", auth=outsider).status_code == 404

    initial = invitations(client, reviewers)
    assert len(initial) == 5
    no_invite = next(handle for handle in reviewers if handle not in initial)
    invitation_id = next(iter(initial.values()))["id"]
    assert call(client, f"/dispatch-invitations/{invitation_id}/preview", auth=reviewers[no_invite]).status_code == 404

    previewed = {handle: preview(client, reviewers[handle], row["id"]) for handle, row in initial.items()}
    first, second, *_ = initial
    assert call(client, f"/dispatch-invitations/{initial[first]['id']}/proposals",
                {"quote_id": previewed[second]["id"]}, auth=reviewers[first]).status_code == 404

    def submit(handle, row, price):
        return call(client, f"/dispatch-invitations/{row['id']}/proposals",
                    {"quote_id": price["id"]}, auth=reviewers[handle])

    with ThreadPoolExecutor(max_workers=5) as pool:
        tasks = {handle: pool.submit(submit, handle, row, previewed[handle]) for handle, row in initial.items()}
        proposals = {handle: expect(future.result(), 201) for handle, future in tasks.items()}
    assert len(expect(call(client, endpoint, method="GET", auth=customer))) == 5
    assert expect(submit(first, initial[first], previewed[first])) == proposals[first]
    assert invitations(client, reviewers) == {}
    discard = f"{endpoint}/{proposals[first]['id']}/discard"
    assert expect(call(client, discard, auth=customer))["status"] == "discarded"
    assert expect(call(client, discard, auth=customer))["status"] == "discarded"
    [(replenished, replacement_invite)] = invitations(client, reviewers).items()
    assert replenished not in initial
    replacement = preview(client, reviewers[replenished], replacement_invite["id"])
    expect(submit(replenished, replacement_invite, replacement), 201)
    assert len(expect(call(client, endpoint, method="GET", auth=customer))) == 5

    blocked_price = previewed[second]
    expect(call(client, "/me/calendar-blocks", {
        "starts_at": blocked_price["starts_at"], "ends_at": blocked_price["ends_at"],
    }, auth=reviewers[second]), 201)
    assert call(client, f"{endpoint}/{proposals[second]['id']}/select", auth=customer).json()["code"] == "EVALUATOR_UNAVAILABLE"
    unavailable = expect(call(client, endpoint + "?include_history=true", method="GET", auth=customer))
    assert next(item for item in unavailable if item["id"] == proposals[second]["id"])["status"] == "unavailable"
    assert len(invitations(client, reviewers)) == 1

    selectable = [handle for handle in proposals if handle not in {first, second}][:2]
    with ThreadPoolExecutor(max_workers=2) as pool:
        competing = {handle: pool.submit(call, client, f"{endpoint}/{proposals[handle]['id']}/select",
                                         auth=customer) for handle in selectable}
        competing = {handle: response.result() for handle, response in competing.items()}
    assert sorted(result.status_code for result in competing.values()) == [201, 409]
    chosen = next(handle for handle, result in competing.items() if result.status_code == 201)
    booking = competing[chosen].json()
    assert booking["company_id"] is None and booking["quote"] == previewed[chosen]
    assert expect(call(client, f"{endpoint}/{proposals[chosen]['id']}/select", auth=customer)) == booking
    assert expect(call(client, f"/bookings/{booking['id']}", method="GET", auth=reviewers[chosen])) == booking
    assert call(client, f"/bookings/{booking['id']}", method="GET", auth=reviewers[first]).status_code == 404
    assert expect(call(client, endpoint, method="GET", auth=customer)) == []
    assert invitations(client, reviewers) == {}
    closed = expect(call(client, f"/independent-requests/{request['id']}/cancel", auth=customer))
    assert closed["status"] == "cancelled"
    assert call(client, f"/bookings/{booking['id']}", method="GET", auth=reviewers[chosen]).status_code == 404

    async def statuses(db):
        rows = (await db.scalars(select(Proposal.status))).all()
        assert rows.count("accepted") == 1 and "active" not in rows
    run(statuses)


def test_worker_expires_refills_and_preserves_home_address_privacy(dispatch_market):
    client, run, actors, slot, reviewers = dispatch_market
    customer = actors["customer"]
    payload = {**slot, "modality": "home", "destination": {"latitude": 18.49, "longitude": -69.93}}
    request = expect(call(client, "/independent-requests", payload, auth=customer,
                          extra={"Idempotency-Key": "dispatch-home-charge"}), 201)
    initial = invitations(client, reviewers)
    assert len(initial) == 5
    reviewer, invited = next(iter(initial.items()))
    assert "destination" not in invited and "customer_id" not in invited
    price = preview(client, reviewers[reviewer], invited["id"])
    assert price["travel_minor"] == 10_500 and "destination" not in price
    created = expect(call(client, f"/dispatch-invitations/{invited['id']}/proposals",
                          {"quote_id": price["id"]}, auth=reviewers[reviewer]), 201)

    async def expire(db):
        req = await db.get(IndependentRequest, UUID(request["id"]))
        req.dispatch_at = now() - timedelta(minutes=1)
        await db.execute(update(Proposal).values(created_at=now() - timedelta(minutes=2),
                                                 expires_at=now() - timedelta(minutes=1)))
        await db.execute(update(DispatchInvitation).where(
            DispatchInvitation.status == "pending",
        ).values(expires_at=now() - timedelta(minutes=1)))
    run(expire)
    assert run(run_dispatch_round)
    more = invitations(client, reviewers)
    assert len(more) == 2 and set(more).isdisjoint(initial)
    path = f"/independent-requests/{request['id']}/proposals"
    assert expect(call(client, path, method="GET", auth=customer)) == []
    history = expect(call(client, path + "?include_history=true", method="GET", auth=customer))
    assert history[0]["id"] == created["id"] and history[0]["status"] == "expired"

    async def close(db):
        req = await db.get(IndependentRequest, UUID(request["id"]))
        req.dispatch_at = req.closes_at = now() - timedelta(minutes=1)
    run(close)
    assert run(run_dispatch_round)
    result = expect(call(client, f"/independent-requests/{request['id']}", method="GET", auth=customer))
    assert result["status"] == "expired" and invitations(client, reviewers) == {}
