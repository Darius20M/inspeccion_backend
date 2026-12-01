import asyncio
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from pydantic import SecretStr

from app.roles.evaluator import routing
from app.roles.evaluator.schemas import Position


def route(distance, duration):
    return {"distance": distance, "duration": duration,
            "geometry": {"type": "LineString", "coordinates": [[-69.93, 18.48], [-69.92, 18.49]]}}


def test_selects_shortest_returned_street_route_with_duration_tiebreak():
    chosen = routing.select_route([route(4100, 500), route(3200, 600), route(3200, 540)], "mapbox")
    assert (chosen.distance_meters, chosen.duration_seconds) == (3200, 540)
    assert chosen.selection == "shortest_available_driving_route"
    assert chosen.coordinates[0] == (-69.93, 18.48)


@pytest.mark.parametrize("distance", [-1, float("nan"), float("inf"), True])
def test_rejects_invalid_route_metrics(distance):
    with pytest.raises(ValueError):
        routing.select_route([route(distance, 500)], "mapbox")


def test_decodes_google_geometry_in_geojson_longitude_latitude_order():
    assert routing.decode_polyline('_p~iF~ps|U_ulLnnqC_mqNvxq`@') == [(-120.2, 38.5), (-120.95, 40.7), (-126.453, 43.252)]
    with pytest.raises(ValueError):
        routing.decode_polyline('_')


def test_mapbox_requests_alternatives_and_full_street_geometry(monkeypatch):
    def dispatch(request):
        assert request.url.params["alternatives"] == "true"
        assert request.url.params["geometries"] == "geojson"
        assert request.url.params["overview"] == "full"
        return httpx.Response(200, json={"routes": [route(4300, 600), route(3900, 620)]})
    original = httpx.AsyncClient
    monkeypatch.setattr(routing.httpx, "AsyncClient", lambda **options: original(**options, transport=httpx.MockTransport(dispatch)))
    monkeypatch.setattr(routing, "get_settings", lambda: SimpleNamespace(mapbox_access_token=SecretStr("test-token"), maps_api_key=None, maps_timeout_seconds=5))
    result = asyncio.run(routing.shortest_driving_route(Position(latitude=18.48, longitude=-69.93), Position(latitude=18.49, longitude=-69.92)))
    assert result.distance_meters == 3900


def test_never_fabricates_a_straight_line_when_maps_are_unavailable(monkeypatch):
    monkeypatch.setattr(routing, "get_settings", lambda: SimpleNamespace(mapbox_access_token=None, maps_api_key=None))
    with pytest.raises(HTTPException) as rejected:
        asyncio.run(routing.shortest_driving_route(Position(latitude=18.48, longitude=-69.93), Position(latitude=18.49, longitude=-69.92)))
    assert rejected.value.status_code == 503
