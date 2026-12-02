from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, WebSocket
from pydantic import BaseModel, ConfigDict, Field

from app.api.dependencies import Database
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.pricing.services.quote import require_customer
from app.roles.customer.state import load_snapshot
from app.roles.evaluator.realtime import serve_realtime
from app.roles.shared import Position
from app.roles.socket_tickets import issue_ticket

router = APIRouter(prefix="/customer", tags=["customer-contracts"])
http = APIRouter(dependencies=[Depends(auth_ip_budget)])


class CustomerSearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # The future implementation must use the existing priced checkout, not client-supplied amounts.
    checkout_id: UUID
    position: Position
    vehicle_description: str = Field(min_length=1, max_length=100)


async def reserved(db, identity):
    await require_customer(db, identity.user.id)
    raise HTTPException(501, detail={"code": "CUSTOMER_REALTIME_NOT_IMPLEMENTED"})


@http.post("/searches", status_code=201, responses={501: {"description": "Reserved contract; not implemented"}})
async def create_search(data: CustomerSearchInput, db: Database, identity: CurrentUser):
    await reserved(db, identity)


@http.get("/searches/{search_id}", responses={501: {"description": "Reserved contract; not implemented"}})
async def get_search(search_id: UUID, db: Database, identity: CurrentUser):
    await reserved(db, identity)


@http.post("/searches/{search_id}/cancel", responses={501: {"description": "Reserved contract; not implemented"}})
async def cancel_search(search_id: UUID, db: Database, identity: CurrentUser):
    await reserved(db, identity)


@http.get("/active-state")
async def active_state(db: Database, identity: CurrentUser, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return await load_snapshot(db, identity.user.id, identity.session.id)


@http.post("/realtime-ticket")
async def customer_realtime_ticket(db: Database, identity: CurrentUser, response: Response):
    await require_customer(db, identity.user.id)
    response.headers["Cache-Control"] = "no-store"
    return await issue_ticket(db, identity.user.id, identity.session.id, "customer")


@router.websocket("/realtime")
async def customer_realtime(websocket: WebSocket):
    await serve_realtime(websocket, "customer", load_snapshot)


router.include_router(http)
