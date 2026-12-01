"""Street-network routing. Never substitute a straight line for a driving route."""
import math

import httpx
from fastapi import HTTPException

from app.core.config import get_settings
from app.integrations.maps.client import ROUTES_URL, waypoint
from app.roles.evaluator.schemas import DrivingRoute, Position


def decode_polyline(encoded: str) -> list[tuple[float, float]]:
    coordinates = []
    index = latitude = longitude = 0
    while index < len(encoded):
        deltas = []
        for _ in range(2):
            value = shift = 0
            while True:
                if index >= len(encoded) or shift > 30:
                    raise ValueError("Invalid polyline")
                byte = ord(encoded[index]) - 63
                index += 1
                if not 0 <= byte <= 63:
                    raise ValueError("Invalid polyline")
                value |= (byte & 31) << shift
                shift += 5
                if byte < 32:
                    break
            deltas.append(~(value >> 1) if value & 1 else value >> 1)
        latitude += deltas[0]
        longitude += deltas[1]
        coordinates.append((longitude / 1e5, latitude / 1e5))
        if len(coordinates) > 20000:
            raise ValueError("Route too large")
    return coordinates


def select_route(candidates: list[dict], provider: str) -> DrivingRoute:
    routes = []
    for item in candidates[:3]:
        distance = item["distance"] if provider == "mapbox" else item["distanceMeters"]
        duration = item["duration"] if provider == "mapbox" else float(item["duration"].removesuffix("s"))
        geometry = item["geometry"]["coordinates"] if provider == "mapbox" else decode_polyline(item["polyline"]["encodedPolyline"])
        if any(type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in (distance, duration)):
            raise ValueError("Invalid route metrics")
        if distance > 100_000_000 or duration > 10_000_000:
            raise ValueError("Invalid route metrics")
        if provider == "mapbox" and item["geometry"]["type"] != "LineString":
            raise ValueError("Invalid route geometry")
        if not 2 <= len(geometry) <= 20000:
            raise ValueError("Invalid route geometry")
        for longitude, latitude in geometry:
            Position(latitude=latitude, longitude=longitude)
        routes.append(DrivingRoute(provider=provider, distance_meters=round(distance), duration_seconds=round(duration), coordinates=geometry))
    if not routes:
        raise HTTPException(422, detail={"code": "DRIVING_ROUTE_NOT_FOUND"})
    return min(routes, key=lambda route: (route.distance_meters, route.duration_seconds))


async def shortest_driving_route(origin: Position, destination: Position) -> DrivingRoute:
    settings = get_settings()
    if not settings.maps_api_key and not settings.mapbox_access_token:
        raise HTTPException(503, detail={"code": "MAPS_NOT_CONFIGURED"})
    try:
        async with httpx.AsyncClient(timeout=settings.maps_timeout_seconds, trust_env=False) as client:
            if settings.mapbox_access_token:
                coordinates = f"{origin.longitude},{origin.latitude};{destination.longitude},{destination.latitude}"
                response = await client.get(f"https://api.mapbox.com/directions/v5/mapbox/driving/{coordinates}", params={
                    "access_token": settings.mapbox_access_token.get_secret_value(), "alternatives": "true",
                    "geometries": "geojson", "overview": "full", "steps": "false",
                })
                provider = "mapbox"
            else:
                response = await client.post(ROUTES_URL, headers={
                    "X-Goog-Api-Key": settings.maps_api_key.get_secret_value(),
                    "X-Goog-FieldMask": "routes.distanceMeters,routes.duration,routes.polyline.encodedPolyline",
                }, json={"origin": waypoint((origin.latitude, origin.longitude)),
                         "destination": waypoint((destination.latitude, destination.longitude)),
                         "travelMode": "DRIVE", "routingPreference": "TRAFFIC_UNAWARE", "computeAlternativeRoutes": True})
                provider = "google"
            response.raise_for_status()
            return select_route(response.json()["routes"], provider)
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, IndexError):
        raise HTTPException(503, detail={"code": "MAPS_UNAVAILABLE"}) from None
