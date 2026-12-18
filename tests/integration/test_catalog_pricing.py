from datetime import timedelta
from uuid import UUID, uuid4

import pyotp
import pytest

from app.core.security import cipher, hash_password, now
from app.integrations.maps import client as maps
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.companies.models.company import Company
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.memberships.models.membership import CompanyMembership
from app.modules.users.models.user import User, UserRole
from tests.integration import test_authentication as auth_test
from tests.integration.test_authentication import PASSWORD, call, login

pytestmark = auth_test.pytestmark
runtime = auth_test.runtime

HOURS = [{"weekday": day, "start_minute": 480, "end_minute": 1080} for day in range(7)]


def expect(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


@pytest.fixture
def marketplace(runtime):
    client, run, _ = runtime
    totp = pyotp.TOTP(pyotp.random_base32())
    ids = {key: uuid4() for key in ("admin", "customer", "outsider", "owner", "team", "busy", "independent", "other", "company")}

    async def seed(db):
        encoded = await hash_password(PASSWORD)
        for key, user_id in ids.items():
            if key != "company":
                db.add(User(id=user_id, email=f"{key}@example.com", full_name=key, password_hash=encoded,
                            active=True, email_verified_at=now(), mfa_method="totp" if key == "admin" else None,
                            totp_secret=cipher("totp_encryption_key").encrypt(totp.secret.encode()).decode()
                            if key == "admin" else None))
        db.add(Company(id=ids["company"], legal_name="Example Workshop", brand_name="Workshop",
                       country_code="DO", status="approved"))
        await db.flush()
        for key, role in (("admin", "PLATFORM_ADMIN"), ("customer", "CUSTOMER"), ("outsider", "CUSTOMER"),
                          ("independent", "EVALUATOR"), ("other", "EVALUATOR")):
            db.add(UserRole(user_id=ids[key], role=role, status="active"))
        for key in ("team", "busy", "independent", "other"):
            db.add(EvaluatorProfile(user_id=ids[key], status="approved"))
        for key, role in (("owner", "OWNER"), ("team", "EVALUATOR"), ("busy", "EVALUATOR")):
            db.add(CompanyMembership(company_id=ids["company"], user_id=ids[key], role=role, active=True))
    run(seed)

    signed_admin = login(client, "admin@example.com", client_type="web")
    admin = expect(call(client, "/auth/mfa/verify", {
        "challenge_token": signed_admin["challenge_token"], "code": totp.now(),
    }))["access_token"]
    actor = {
        key: login(client, f"{key}@example.com")["access_token"]
        for key in ("customer", "outsider", "owner", "team", "independent", "other")
    }
    actor["admin"] = admin

    market = expect(call(client, "/admin/markets/do/santo-domingo", {
        "name": "Santo Domingo", "currency": "DOP", "timezone": "America/Santo_Domingo",
        "estimate_min_samples": 2, "travel_policy": {"included_meters": 2_000, "per_km_minor": 7_000},
    }, auth=admin), 201)
    service = expect(call(client, "/admin/service-types/precompra", {
        "name": "Inspección precompra", "default_duration_minutes": 60,
    }, auth=admin, method="PUT"))
    sedan = expect(call(client, "/admin/vehicle-classes/sedan", {"name": "Sedán"}, auth=admin, method="PUT"))
    suv = expect(call(client, "/admin/vehicle-classes/suv", {"name": "SUV"}, auth=admin, method="PUT"))
    starts_at = (now() + timedelta(days=1)).replace(hour=15, minute=0, second=0, microsecond=0)
    return client, run, ids, actor, market["id"], service["id"], sedan["id"], suv["id"], starts_at


def center_fields(service):
    return {
        "name": "Local de inspección", "address": "Dirección de prueba",
        "latitude": 18.48, "longitude": -69.92, "capacity": 1, "hours": HOURS,
        "service_type_ids": [service],
    }


def test_company_quotes_center_capacity_distance_versions_and_ownership(marketplace, monkeypatch):
    client, run, ids, actor, market, service, sedan, suv, starts = marketplace
    company_path = f"/companies/{ids['company']}/provider"
    company = expect(call(client, company_path, {"market_id": market, "display_name": "Taller"}, method="PUT",
                          auth=actor["owner"]))
    provider_id = company["id"]
    prefix = f"/providers/{provider_id}"
    assert call(client, "/admin/service-types/no-permitido", {"name":"X", "default_duration_minutes":20},
                auth=actor["owner"], method="PUT").status_code == 403
    assert call(client, prefix + "/coverage", method="GET", auth=actor["outsider"]).status_code == 404

    fields = center_fields(service)
    instructions = "Entrada por el parqueo lateral"
    center = expect(call(client, prefix + "/centers", {**fields, "entrance_instructions": f"  {instructions}  ",
                         "public_entrance_instructions": "Usa la entrada principal."},
                         auth=actor["owner"]), 201)
    assert center["entrance_instructions"] == instructions
    assert call(client, f"{prefix}/centers/{center['id']}", fields, method="PUT",
                auth=actor["outsider"]).status_code == 404
    [public_center] = expect(call(client, prefix + "/centers", method="GET"))
    assert public_center["id"] == center["id"] and public_center["entrance_instructions"] is None
    assert public_center["public_entrance_instructions"] == "Usa la entrada principal."
    directions_path = f"{prefix}/centers/{center['id']}/public-directions"
    directions = {"public_entrance_instructions": "Sigue la señal de recepción."}
    assert call(client, directions_path, directions, method="PATCH", auth=actor["outsider"]).status_code == 404
    assert expect(call(client, directions_path, directions, method="PATCH", auth=actor["owner"])) == directions
    expect(call(client, "/me/availability", {"company_id": str(ids["company"]), "hours": HOURS},
                auth=actor["team"], method="PUT"))

    coverage = {"latitude": 18.48, "longitude": -69.92, "max_drive_meters": 12_000}
    expect(call(client, prefix + "/coverage", coverage, auth=actor["owner"], method="PUT"))
    rate_path = f"{prefix}/rates/{service}/{sedan}"
    center_rate = expect(call(client, rate_path + "/center", {"base_minor": 210_000}, auth=actor["owner"], method="PUT"))
    home_rate = expect(call(client, rate_path + "/home", {"base_minor": 250_000}, auth=actor["owner"], method="PUT"))
    expect(call(client, f"{prefix}/rates/{service}/{suv}/center", {"base_minor": 310_000},
                auth=actor["owner"], method="PUT"))
    assert len(expect(call(client, prefix + "/rates", method="GET"))) == 3
    history_path = f"{prefix}/management/rates/{home_rate['id']}/versions"
    assert call(client, history_path, method="GET", auth=actor["outsider"]).status_code == 404
    assert expect(call(client, history_path, method="GET", auth=actor["owner"]))[0]["version"] == 1

    core = {"provider_id": provider_id, "service_type_id": service, "vehicle_class_id": sedan,
            "starts_at": starts.isoformat()}
    at_center = {**core, "modality": "center", "center_id": center["id"]}
    home = {**core, "modality": "home", "destination": {"latitude": 18.49, "longitude": -69.93}}
    assert call(client, "/quotes", {**at_center, "distance_meters": 1}, auth=actor["customer"]).status_code == 422
    assert call(client, "/quotes", at_center, auth=actor["owner"]).status_code == 403
    original = expect(call(client, "/quotes", at_center, auth=actor["customer"]), 201)
    assert original["total_minor"] == 210_000 and original["travel_minor"] == original["distance_meters"] == 0
    assert original["rate_id"] == center_rate["id"]
    assert original["center"]["address"] == fields["address"]
    assert "destination" not in original and "customer_id" not in original
    quote_path = f"/quotes/{original['id']}"
    assert call(client, quote_path, method="GET", auth=actor["outsider"]).status_code == 404
    saved_center = expect(call(client, f"{prefix}/centers/{center['id']}", {**fields, "address": "Otra dirección"},
                               method="PUT", auth=actor["owner"]))
    assert saved_center["entrance_instructions"] == instructions
    assert saved_center["public_entrance_instructions"] == directions["public_entrance_instructions"]
    assert expect(call(client, quote_path, method="GET", auth=actor["customer"])) == original

    async def occupy(db):
        block = CalendarBlock(evaluator_id=ids["busy"], center_id=center_uuid, source="booking",
                              status="confirmed", starts_at=starts, ends_at=starts + timedelta(minutes=30))
        db.add(block)
    center_uuid = UUID(center["id"])
    run(occupy)
    assert call(client, "/quotes", at_center, auth=actor["customer"]).status_code == 409

    absence = {"starts_at": starts.isoformat(), "ends_at": (starts + timedelta(hours=1)).isoformat()}
    personal = expect(call(client, "/me/calendar-blocks", absence, auth=actor["team"]), 201)
    assert call(client, "/me/calendar-blocks", absence, auth=actor["team"]).status_code == 409

    async def route(origin, destination):
        assert origin == (18.48, -69.92) and destination == (18.49, -69.93)
        return 4_050
    monkeypatch.setattr(maps, "driving_distance", route)
    assert call(client, "/quotes", home, auth=actor["customer"]).status_code == 409
    assert call(client, f"/me/calendar-blocks/{personal['id']}", method="DELETE", auth=actor["outsider"]).status_code == 404
    assert call(client, f"/me/calendar-blocks/{personal['id']}", method="DELETE", auth=actor["team"]).status_code == 204
    first = expect(call(client, "/quotes", home, auth=actor["customer"]), 201)
    assert (first["distance_meters"], first["travel_minor"], first["total_minor"]) == (4_050, 14_350, 264_350)
    second_rate = expect(call(client, rate_path + "/home", {"base_minor": 270_000}, auth=actor["owner"], method="PUT"))
    repeat = expect(call(client, rate_path + "/home", {"base_minor": 270_000}, auth=actor["owner"], method="PUT"))
    assert second_rate["version"] == repeat["version"] == 2 and second_rate["id"] == home_rate["id"]
    policy = expect(call(client, f"/admin/markets/{market}/travel-policy", {
        "included_meters": 0, "per_km_minor": 10_000, "tax_bps": 1_000,
    }, auth=actor["admin"], method="PUT"))
    second = expect(call(client, "/quotes", home, auth=actor["customer"]), 201)
    assert (second["rate_version"], second["policy_version"]) == (2, policy["version"])
    assert (second["base_minor"], second["travel_minor"], second["tax_minor"], second["total_minor"]) == (
        270_000, 40_500, 31_050, 341_550,
    )
    assert expect(call(client, f"/quotes/{first['id']}", method="GET", auth=actor["customer"])) == first
    assert [row["version"] for row in expect(call(client, history_path, method="GET", auth=actor["owner"]))] == [2, 1]


def test_independent_estimates_apply_mode_availability_and_limits(marketplace, monkeypatch):
    client, _, _, actor, market, service, sedan, _, starts = marketplace
    for index, key in enumerate(("independent", "other")):
        provider = expect(call(client, "/me/provider", {"market_id": market, "display_name": key},
                               auth=actor[key], method="PUT"))
        prefix = f"/providers/{provider['id']}"
        expect(call(client, "/me/availability", {"hours": HOURS}, auth=actor[key], method="PUT"))
        expect(call(client, prefix + "/coverage", {
            "latitude": 18.48, "longitude": -69.92 + 0.01 * index, "max_drive_meters": 15_000,
        }, auth=actor[key], method="PUT"))
        for modality in ("center", "home"):
            expect(call(client, f"{prefix}/rates/{service}/{sedan}/{modality}", {
                "base_minor": 200_000 + 25_000 * index,
            }, auth=actor[key], method="PUT"))
        expect(call(client, prefix + "/centers", center_fields(service), auth=actor[key]), 201)

    async def route(origin, _):
        return 3_500 if abs(origin[1] + 69.92) < 0.001 else 4_500
    monkeypatch.setattr(maps, "driving_distance", route)
    slot = {"market_id": market, "service_type_id": service, "vehicle_class_id": sedan,
            "starts_at": starts.isoformat()}
    center = expect(call(client, "/price-estimates", {**slot, "modality": "center"}, auth=actor["customer"]))
    assert (center["status"], center["min_minor"], center["max_minor"]) == ("available", 200_000, 225_000)
    home_slot = {**slot, "modality": "home", "destination": {"latitude": 18.49, "longitude": -69.93}}
    home = expect(call(client, "/price-estimates", home_slot, auth=actor["customer"]))
    assert (home["min_minor"], home["max_minor"], home["currency"]) == (210_500, 242_500, "DOP")
    expect(call(client, "/me/availability", {"hours": []}, auth=actor["other"], method="PUT"))
    sparse = expect(call(client, "/price-estimates", home_slot, auth=actor["customer"]))
    assert sparse["status"] == "insufficient_samples" and sparse["min_minor"] is None
