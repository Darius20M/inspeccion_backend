from uuid import UUID

from sqlalchemy import select

from app.modules.catalog.models.service_type import VehicleClass
from app.modules.vehicles.models.vehicle import CustomerVehicle


def customer_vehicles(owner_id: UUID):
    return select(CustomerVehicle).join(VehicleClass).where(
        CustomerVehicle.owner_id == owner_id, VehicleClass.active.is_(True),
    )
