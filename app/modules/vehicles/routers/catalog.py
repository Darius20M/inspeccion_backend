from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import RedirectResponse

from app.api.dependencies import Database
from app.integrations.storage.client import StorageUnavailable
from app.modules.auth.repositories.authentication import limit
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.vehicles.repositories.catalog import model_page
from app.modules.vehicles.schemas.intelligence import VinLookup, VinLookupView
from app.modules.vehicles.schemas.vehicle import VehicleModelPage, VehicleModelView
from app.modules.vehicles.services.catalog_photos import PHOTO_PATH, photo_url, signed_photo_url
from app.modules.vehicles.services.intelligence import lookup_view

router = APIRouter(tags=["vehicle catalog"])


@router.post("/vehicle-intelligence/lookup", response_model=VinLookupView, response_model_exclude_none=True,
             dependencies=[Depends(auth_ip_budget)])
async def decode_vehicle(data: VinLookup, db: Database, identity: CurrentUser):
    await limit(db, "vehicle_lookup_user", str(identity.user.id), 12, 60)
    return await lookup_view(db, data.vin)


@router.get("/vehicle-models", response_model=VehicleModelPage, dependencies=[Depends(auth_ip_budget)])
async def list_vehicle_models(
    db: Database,
    q: Annotated[str, Query(max_length=80)] = "",
    after: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 24,
):
    page = await model_page(db, q, after, limit + 1)
    items = [VehicleModelView(id=model.id, make=model.make, model=model.model, category=category.name,
                              category_code=category.code, vehicle_class_id=category.id, photo_url=photo_url(model.photo_key))
             for model, category in page[:limit]]
    return VehicleModelPage(items=items, next_cursor=items[-1].id if len(page) > limit else None)


@router.get(PHOTO_PATH + "{collection}/{filename}", response_class=RedirectResponse)
def vehicle_model_photo(collection: str, filename: str):
    try:
        destination = signed_photo_url(collection, filename)
    except StorageUnavailable:
        raise HTTPException(503, detail={"code": "VEHICLE_PHOTO_UNAVAILABLE"}) from None
    if destination is None:
        raise HTTPException(404, detail={"code": "VEHICLE_PHOTO_NOT_FOUND"})
    return RedirectResponse(destination, headers={"Cache-Control": "public, max-age=60"})
