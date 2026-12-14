import asyncio
import json
from datetime import timedelta
from typing import Literal

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AuthRejected
from app.core.security import now
from app.modules.auth.repositories.authentication import limit
from app.modules.vehicles.models.intelligence import VinLookupCache
from app.modules.vehicles.repositories.catalog import model_page
from app.modules.vehicles.schemas.intelligence import VehicleIntelligence, VinLookupView
from app.modules.vehicles.schemas.vehicle import VehicleModelView
from app.modules.vehicles.services.catalog_photos import photo_url
from app.modules.vehicles.services.intelligence_data import mapping, normalize_intelligence, normalized_name, with_recommendations

Status = Literal["found", "invalid", "no_data", "unavailable"]
MAX_RESPONSE_BYTES = 2_000_000


async def upstream_lookup(vin: str) -> tuple[Status, VehicleIntelligence | None]:
    try:
        async with asyncio.timeout(5), httpx.AsyncClient(timeout=4, follow_redirects=False) as client:
            async with client.stream("GET", f"https://mcp.vin/api/vin/{vin}", headers={"Accept": "application/json"}) as response:
                if response.status_code not in {200, 400, 404, 422}:
                    return "unavailable", None
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                        return "unavailable", None
                    body.extend(chunk)
                payload = mapping(json.loads(body))
        if payload.get("valid") is False:
            return "invalid", None
        data = normalize_intelligence(payload, vin, now())
    except (TimeoutError, httpx.HTTPError, ValueError, RecursionError):
        return "unavailable", None
    return ("found", data) if data else ("no_data", None)


async def cached_intelligence(db: AsyncSession, vin: str) -> dict | None:
    cached = await db.get(VinLookupCache, vin)
    return cached.intelligence if cached else None


async def lookup_intelligence(db: AsyncSession, vin: str) -> tuple[Status, VehicleIntelligence | None]:
    cached = await db.get(VinLookupCache, vin)
    if cached and cached.expires_at > now():
        return cached.status, VehicleIntelligence.model_validate(cached.intelligence) if cached.intelligence else None

    # Serialize requests for the same VIN across API workers without queuing in the app.
    locked = await db.scalar(select(func.pg_try_advisory_xact_lock(func.hashtextextended(vin, 31672))))
    cached = await db.get(VinLookupCache, vin, populate_existing=True)
    if cached and (cached.expires_at > now() or not locked):
        return cached.status, VehicleIntelligence.model_validate(cached.intelligence) if cached.intelligence else None
    if not locked:
        return "unavailable", None
    try:
        # The published report limit is 30 requests/minute per IP.
        await limit(db, "vehicle_lookup_provider", "mcp.vin", 24, 60)
    except AuthRejected:
        return ("found", VehicleIntelligence.model_validate(cached.intelligence)) if cached and cached.intelligence else ("unavailable", None)
    status, data = await upstream_lookup(vin)
    ttl = {"found": timedelta(days=7), "invalid": timedelta(hours=1), "no_data": timedelta(hours=3),
           "unavailable": timedelta(seconds=60)}[status]
    if cached is None:
        cached = VinLookupCache(vin=vin)
        db.add(cached)
    if status == "unavailable" and cached.intelligence:
        status, data = "found", VehicleIntelligence.model_validate(cached.intelligence)
    cached.status = status
    cached.intelligence = data.model_dump(mode="json") if data else None
    cached.expires_at = now() + ttl
    return status, data


async def lookup_view(db: AsyncSession, vin: str) -> VinLookupView:
    status, info = await lookup_intelligence(db, vin)
    if info is None:
        return VinLookupView(status=status)
    name = normalized_name(f"{info.make} {info.model}")
    candidates = await model_page(db, f"{info.make} {info.model}", None, 40)
    matches = [(model, category) for model, category in candidates
               if normalized_name(f"{model.make} {model.model}") == name]
    catalog_model = None
    if len(matches) == 1:
        model, category = matches[0]
        catalog_model = VehicleModelView(id=model.id, make=model.make, model=model.model, category=category.name,
                                         category_code=category.code, vehicle_class_id=category.id,
                                         photo_url=photo_url(model.photo_key))
    return VinLookupView(status=status, intelligence=with_recommendations(info), catalog_model=catalog_model)
