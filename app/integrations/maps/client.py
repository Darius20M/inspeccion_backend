from dataclasses import dataclass
from math import isfinite

import httpx
from fastapi import HTTPException

from app.core.config import get_settings

Point = tuple[float, float]
ROUTES_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"


async def reverse_address(point: Point) -> str | None:
    settings = get_settings()
    if not settings.mapbox_access_token:
        return None
    try:
        async with httpx.AsyncClient(timeout=settings.maps_timeout_seconds, trust_env=False) as client:
            response = await client.get("https://api.mapbox.com/search/geocode/v6/reverse", params={
                "latitude": point[0], "longitude": point[1], "language": "es",
                "access_token": settings.mapbox_access_token.get_secret_value(),
            })
            response.raise_for_status()
            features = response.json().get("features") or []
            if features:
                properties = features[0].get("properties") or {}
                address = properties.get("full_address") or properties.get("name")
                if isinstance(address, str):
                    return address.strip()[:240] or None
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        return None
    return None


def waypoint(point: Point) -> dict:
    latitude, longitude = point
    return {"location": {"latLng": {"latitude": latitude, "longitude": longitude}}}


async def driving_distance(origin: Point, destination: Point) -> int:
    if origin == destination:
        return 0
    settings = get_settings()
    if not settings.maps_api_key and not settings.mapbox_access_token and settings.maps_osrm_url:
        return (await driving_route(origin, destination)).distance_meters
    if not settings.maps_api_key and not settings.mapbox_access_token:
        raise HTTPException(503, detail={"code": "MAPS_NOT_CONFIGURED"})
    try:
        async with httpx.AsyncClient(timeout=settings.maps_timeout_seconds, trust_env=False) as client:
            if not settings.maps_api_key:
                coordinates = f"{origin[1]},{origin[0]};{destination[1]},{destination[0]}"
                result = await client.get(f"https://api.mapbox.com/directions/v5/mapbox/driving/{coordinates}",
                                          params={"access_token": settings.mapbox_access_token.get_secret_value(),
                                                  "overview": "false"})
                result.raise_for_status()
                routes = result.json().get("routes", [])
                if not routes:
                    raise HTTPException(422, detail={"code": "DRIVING_ROUTE_NOT_FOUND"})
                meters = routes[0]["distance"]
                if type(meters) not in (float, int) or not 0 <= meters <= 100_000_000:
                    raise ValueError("Invalid route distance")
                return round(meters)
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


@dataclass(frozen=True, slots=True)
class DrivingRoute:
    distance_meters: int
    duration_seconds: int
    points: list[Point]


def route_from_geometry(distance: float, duration: float, geometry: dict) -> DrivingRoute:
    if not 0 <= distance <= 100_000_000 or not 0 <= duration <= 604_800 or geometry["type"] != "LineString":
        raise ValueError("Invalid route metrics")
    points = [(lat, lng) for lng, lat in geometry["coordinates"]]
    if not 2 <= len(points) <= 20_000 or any(
        not isfinite(lat) or not isfinite(lng) or abs(lat) > 90 or abs(lng) > 180 for lat, lng in points
    ):
        raise ValueError("Invalid route geometry")
    return DrivingRoute(round(distance), round(duration), points)


async def driving_route(origin: Point, destination: Point) -> DrivingRoute:
    if origin == destination:
        return DrivingRoute(0, 0, [origin, destination])
    settings = get_settings()
    if not settings.mapbox_access_token and not settings.maps_osrm_url:
        raise HTTPException(503, detail={"code": "MAPS_NOT_CONFIGURED"})
    coordinates = f"{origin[1]},{origin[0]};{destination[1]},{destination[0]}"
    params = {"overview": "full", "geometries": "geojson", "steps": "false"}
    if settings.mapbox_access_token:
        url = f"https://api.mapbox.com/directions/v5/mapbox/driving/{coordinates}"
        params["access_token"] = settings.mapbox_access_token.get_secret_value()
    else:
        url = f"{str(settings.maps_osrm_url).rstrip('/')}/route/v1/driving/{coordinates}"
    try:
        async with httpx.AsyncClient(timeout=settings.maps_timeout_seconds, trust_env=False) as client:
            result = await client.get(url, params=params)
        if result.status_code in {404, 422} and result.json().get("code") in {"NoRoute", "NoSegment"}:
            raise HTTPException(422, detail={"code": "DRIVING_ROUTE_NOT_FOUND"})
        result.raise_for_status()
        routes = result.json().get("routes")
        if not routes:
            raise HTTPException(422, detail={"code": "DRIVING_ROUTE_NOT_FOUND"})
        route = routes[0]
        return route_from_geometry(route["distance"], route["duration"], route["geometry"])
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, IndexError):
        raise HTTPException(503, detail={"code": "MAPS_UNAVAILABLE"}) from None
