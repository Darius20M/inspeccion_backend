from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.models.service_type import VehicleClass
from app.modules.vehicles.models.vehicle import CustomerVehicle
from app.modules.vehicles.schemas.vehicle import VehicleInput


async def add_vehicle(db: AsyncSession, owner_id: UUID, data: VehicleInput) -> CustomerVehicle:
    category = await db.get(VehicleClass, data.vehicle_class_id)
    if not category or not category.active:
        raise HTTPException(404, detail={"code": "VEHICLE_CLASS_NOT_FOUND"})
    count = await db.scalar(select(func.count()).select_from(CustomerVehicle).where(CustomerVehicle.owner_id == owner_id))
    if count >= 30:
        raise HTTPException(409, detail={"code": "VEHICLE_LIMIT_REACHED"})
    vehicle = CustomerVehicle(owner_id=owner_id, **data.model_dump())
    db.add(vehicle)
    await db.flush()
    return vehicle


async def remove_vehicle(db: AsyncSession, owner_id: UUID, vehicle_id: UUID) -> None:
    removed = await db.scalar(delete(CustomerVehicle).where(
        CustomerVehicle.id == vehicle_id, CustomerVehicle.owner_id == owner_id,
    ).returning(CustomerVehicle.id))
    if removed is None:
        raise HTTPException(404, detail={"code": "VEHICLE_NOT_FOUND"})
