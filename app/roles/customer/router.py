from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.api.dependencies import Database
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.pricing.services.quote import require_customer
from app.roles.shared import Position

router = APIRouter(prefix="/customer", tags=["customer-contracts"], dependencies=[Depends(auth_ip_budget)])


class CustomerSearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # The future implementation must use the existing priced checkout, not client-supplied amounts.
    checkout_id: UUID
    position: Position
    vehicle_description: str = Field(min_length=1, max_length=100)


async def reserved(db, identity):
    await require_customer(db, identity.user.id)
    raise HTTPException(501, detail={"code": "CUSTOMER_REALTIME_NOT_IMPLEMENTED"})


@router.post("/searches", status_code=201, responses={501: {"description": "Reserved contract; not implemented"}})
async def create_search(data: CustomerSearchInput, db: Database, identity: CurrentUser):
    await reserved(db, identity)


@router.get("/searches/{search_id}", responses={501: {"description": "Reserved contract; not implemented"}})
async def get_search(search_id: UUID, db: Database, identity: CurrentUser):
    await reserved(db, identity)


@router.post("/searches/{search_id}/cancel", responses={501: {"description": "Reserved contract; not implemented"}})
async def cancel_search(search_id: UUID, db: Database, identity: CurrentUser):
    await reserved(db, identity)


@router.post("/realtime-ticket", responses={501: {"description": "Reserved contract; not implemented"}})
async def customer_realtime_ticket(db: Database, identity: CurrentUser):
    await reserved(db, identity)
