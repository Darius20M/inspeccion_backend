import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from pydantic import SecretStr

from app.integrations.maps import client as maps

ORIGIN = (18.48, -69.92)
DESTINATION = (18.49, -69.93)


@pytest.mark.parametrize(
    "status, body, expected",
    [
        (200, {"routes": [{"distanceMeters": 4050}]}, 4050),
        (200, {"routes": []}, "DRIVING_ROUTE_NOT_FOUND"),
        (200, {"routes": [{"distanceMeters": -1}]}, "MAPS_UNAVAILABLE"),
        (403, {"error": "simulated upstream failure"}, "MAPS_UNAVAILABLE"),
    ],
)
def test_compute_routes_uses_server_credentials_and_validates_upstream(monkeypatch, status, body, expected):
    def dispatch(request):
        assert str(request.url) == maps.ROUTES_URL
        assert request.method == "POST"
        assert request.headers["X-Goog-Api-Key"] == "testing-route-key"
        assert request.headers["X-Goog-FieldMask"] == "routes.distanceMeters"
        data = json.loads(request.content)
        assert data["origin"] == maps.waypoint(ORIGIN)
        assert data["destination"] == maps.waypoint(DESTINATION)
        assert "testing-route-key" not in request.url.query.decode()
        return httpx.Response(status, json=body)

    settings = SimpleNamespace(maps_api_key=SecretStr("testing-route-key"), maps_timeout_seconds=5)
    async_client = httpx.AsyncClient
    monkeypatch.setattr(maps, "get_settings", lambda: settings)
    monkeypatch.setattr(maps.httpx, "AsyncClient", lambda **options: async_client(
        **options, transport=httpx.MockTransport(dispatch),
    ))

    if isinstance(expected, int):
        assert asyncio.run(maps.driving_distance(ORIGIN, DESTINATION)) == expected
    else:
        with pytest.raises(HTTPException) as rejected:
            asyncio.run(maps.driving_distance(ORIGIN, DESTINATION))
        assert rejected.value.detail == {"code": expected}
