from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select

from app.api.dependencies import Database
from app.modules.auth.repositories.authentication import audit
from app.modules.auth.services.authorization import PlatformAdmin, auth_ip_budget
from app.modules.catalog.models.service_type import ServiceType, VehicleClass
from app.modules.catalog.repositories.service_type import active_entries, store_entry
from app.modules.catalog.schemas.service_type import (
    Code,
    ServiceInput,
    ServiceView,
    VehicleClassInput,
    VehicleClassView,
)

router = APIRouter(tags=["catalog"], dependencies=[Depends(auth_ip_budget)])
PageLimit = Annotated[int, Query(ge=1, le=100)]


def catalog_page(model, after: UUID | None, limit: int, *, public: bool = True):
    query = active_entries(model) if public else select(model)
    if after:
        query = query.where(model.id > after)
    return query.order_by(model.id).limit(limit)


@router.get("/service-types", response_model=list[ServiceView])
async def list_services(db: Database, after: UUID | None = None, limit: PageLimit = 30):
    return (await db.scalars(catalog_page(ServiceType, after, limit))).all()


@router.get("/vehicle-classes", response_model=list[VehicleClassView])
async def list_classes(db: Database, after: UUID | None = None, limit: PageLimit = 30):
    return (await db.scalars(catalog_page(VehicleClass, after, limit))).all()


@router.put("/admin/service-types/{code}", response_model=ServiceView)
async def upsert_service(code: Code, data: ServiceInput, db: Database, identity: PlatformAdmin):
    entry = await store_entry(db, ServiceType, code, data.model_dump())
    audit(db, "catalog_service_updated", identity.user.id, entry.id)
    return entry


@router.get("/admin/service-types", response_model=list[ServiceView])
async def list_all_services(db: Database, identity: PlatformAdmin, after: UUID | None = None, limit: PageLimit = 30):
    return (await db.scalars(catalog_page(ServiceType, after, limit, public=False))).all()


@router.put("/admin/vehicle-classes/{code}", response_model=VehicleClassView)
async def upsert_class(code: Code, data: VehicleClassInput, db: Database, identity: PlatformAdmin):
    entry = await store_entry(db, VehicleClass, code, data.model_dump())
    audit(db, "catalog_class_updated", identity.user.id, entry.id)
    return entry


@router.get("/admin/vehicle-classes", response_model=list[VehicleClassView])
async def list_all_classes(db: Database, identity: PlatformAdmin, after: UUID | None = None, limit: PageLimit = 30):
    return (await db.scalars(catalog_page(VehicleClass, after, limit, public=False))).all()
