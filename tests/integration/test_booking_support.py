from uuid import uuid4

from tests.integration.test_authentication import call
from tests.integration.test_catalog_pricing import expect
from tests.integration.test_company_bookings import company_offer, marketplace, pytestmark, quote_and_submit, runtime


def test_customer_creates_case_and_platform_resolves_it(company_offer):
    client, _, ids, actors, company_id, local, _, _ = company_offer
    customer = actors["customer"]
    _, request = quote_and_submit(client, local, customer)
    booking = expect(call(client, f"/companies/{company_id}/inspection-requests/{request['id']}/assign",
                          {"evaluator_id": str(ids["team"])}, auth=actors["owner"]), 201)
    path = f"/bookings/{booking['id']}/support-cases"
    admin_path = "/admin/booking-support-cases"
    body = {"id": str(uuid4()), "category": "report", "description": "  Necesito entender un punto del informe. "}
    assert expect(call(client, path, auth=customer, method="GET")) == []
    assert call(client, path, body, auth=actors["outsider"]).status_code == 404
    assert call(client, path, auth=actors["team"], method="GET").status_code == 403
    assert call(client, admin_path, auth=customer, method="GET").status_code == 403
    for invalid in ({"description": "breve"}, {"category": "invalid"}, {"description": "Mensaje inválido\x00"}):
        assert call(client, path, {**body, **invalid}, auth=customer).status_code == 422

    case = expect(call(client, path, body, auth=customer), 201)
    assert case["booking_id"] == booking["id"] and case["description"] == body["description"].strip()
    assert case["response"] is None and case["resolved_at"] is None
    assert expect(call(client, path, body, auth=customer)) == case
    assert call(client, path, {**body, "category": "payment"}, auth=customer).status_code == 409
    assert expect(call(client, path, auth=customer, method="GET")) == [case]
    assert expect(call(client, f"{path}?before={case['id']}", auth=customer, method="GET")) == []
    queue = expect(call(client, f"{admin_path}?status=open", auth=actors["admin"], method="GET"))
    assert queue["total"] == 1 and queue["items"][0]["booking_id"] == booking["id"]
    assert queue["items"][0]["service_name"] == "Inspección precompra"
    assert queue["items"][0]["evaluator_name"] == booking["evaluator"]["full_name"]
    assert "email" not in queue["items"][0]

    reply_path = f"{admin_path}/{case['id']}/response"
    reply = {"response": "Puedes abrir el detalle desde el informe publicado."}
    assert call(client, reply_path, reply, auth=customer, method="PUT").status_code == 403
    resolved = expect(call(client, reply_path, reply, auth=actors["admin"], method="PUT"))
    assert resolved["response"] == reply["response"] and resolved["resolved_at"]
    assert expect(call(client, reply_path, reply, auth=actors["admin"], method="PUT")) == resolved
    assert call(client, reply_path, {"response": "Intento de reemplazar la respuesta."},
                auth=actors["admin"], method="PUT").status_code == 409
    assert expect(call(client, f"{admin_path}?status=open", auth=actors["admin"], method="GET"))["total"] == 0
    assert expect(call(client, f"{admin_path}?status=resolved", auth=actors["admin"], method="GET"))["total"] == 1
    assert expect(call(client, path, auth=customer, method="GET")) == [resolved]
    assert call(client, path, auth=actors["outsider"], method="GET").status_code == 404
