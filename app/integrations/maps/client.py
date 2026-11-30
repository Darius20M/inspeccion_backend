import httpx
from fastapi import HTTPException

from app.core.config import get_settings

Point = tuple[float, float]
ROUTES_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"


def waypoint(point: Point) -> dict:
    latitude, longitude = point
    return {"location": {"latLng": {"latitude": latitude, "longitude": longitude}}}


async def driving_distance(origin: Point, destination: Point) -> int:
    if origin == destination:
        return 0
    settings = get_settings()
    if not settings.maps_api_key:
        raise HTTPException(503, detail={"code": "MAPS_NOT_CONFIGURED"})
    try:
        async with httpx.AsyncClient(timeout=settings.maps_timeout_seconds, trust_env=False) as client:
            result = await client.post(ROUTES_URL, headers={
                "X-Goog-Api-Key": settings.maps_api_key.get_secret_value(),
                "X-Goog-FieldMask": "routes.distanceMeters",
            }, json={
                "origin": waypoint(origin), "destination": waypoint(destination),
                "travelMode": "DRIVE", "routingPreference": "TRAFFIC_UNAWARE",
            })
            result.raise_for_status()
            routes = result.json().get("routes", [])
            if not routes:
                raise HTTPException(422, detail={"code": "DRIVING_ROUTE_NOT_FOUND"})
            meters = routes[0]["distanceMeters"]
            if type(meters) is not int or not 0 <= meters <= 100_000_000:
                raise ValueError("Invalid route distance")
            return meters
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, IndexError):
        raise HTTPException(503, detail={"code": "MAPS_UNAVAILABLE"}) from None
