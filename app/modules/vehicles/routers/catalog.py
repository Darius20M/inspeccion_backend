from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from app.api.dependencies import Database
from app.modules.auth.services.authorization import auth_ip_budget
from app.modules.vehicles.repositories.catalog import model_page
from app.modules.vehicles.schemas.vehicle import VehicleModelPage, VehicleModelView

router = APIRouter(tags=["vehicle catalog"], dependencies=[Depends(auth_ip_budget)])


@router.get("/vehicle-models", response_model=VehicleModelPage)
async def list_vehicle_models(
    db: Database,
    q: Annotated[str, Query(max_length=80)] = "",
    after: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 24,
):
    page = await model_page(db, q, after, limit + 1)
    items = [VehicleModelView(id=model.id, make=model.make, model=model.model, category=category.name,
                              category_code=category.code, vehicle_class_id=category.id)
             for model, category in page[:limit]]
    return VehicleModelPage(items=items, next_cursor=items[-1].id if len(page) > limit else None)
