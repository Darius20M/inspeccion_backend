from uuid import UUID

from fastapi import APIRouter, Depends, Response

from app.api.dependencies import Database
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.pricing.services.quote import require_customer
from app.modules.vehicles.models.vehicle import CustomerVehicle
from app.modules.vehicles.repositories.vehicle import customer_vehicles
from app.modules.vehicles.schemas.vehicle import VehicleInput, VehicleView
from app.modules.vehicles.services.vehicle import add_vehicle, remove_vehicle

router = APIRouter(prefix="/me/vehicles", tags=["customer vehicles"], dependencies=[Depends(auth_ip_budget)])


@router.get("", response_model=list[VehicleView])
async def list_customer_vehicles(db: Database, identity: CurrentUser):
    await require_customer(db, identity.user.id)
    return (await db.scalars(customer_vehicles(identity.user.id).order_by(CustomerVehicle.name, CustomerVehicle.id))).all()


@router.post("", response_model=VehicleView, status_code=201)
async def create_customer_vehicle(data: VehicleInput, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    await require_customer(db, actor.id)
    return await add_vehicle(db, actor.id, data)


@router.delete("/{vehicle_id}", status_code=204)
async def delete_customer_vehicle(vehicle_id: UUID, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    await remove_vehicle(db, actor.id, vehicle_id)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
