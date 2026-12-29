from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from fastapi import APIRouter, Depends, Request, Response, WebSocket

from app.api.dependencies import Database
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.notifications.services.offer_card import OfferAnswer, answer_offer
from app.modules.platform.settings import require_module
from app.roles.evaluator import notifications, service
from app.roles.evaluator.realtime import serve
from app.roles.evaluator.schemas import Assignment, RequestAddress, SearchCommand, Snapshot, StartSearch, UpdatePosition

router = APIRouter(prefix="/evaluator", tags=["evaluator"])
http = APIRouter(dependencies=[Depends(auth_ip_budget)])


@http.get("/notifications", response_model=notifications.EvaluatorNotifications)
async def evaluator_notifications(db: Database, identity: CurrentUser, include_ratings: bool = False):
    return await notifications.read_notifications(db, identity.user.id, include_ratings=include_ratings)


@http.put("/notifications/read", status_code=204)
async def evaluator_notifications_read(data: notifications.ReadNotifications, db: Database, identity: CurrentUser):
    evaluator = await confirm_current_session(db, identity)
    await notifications.mark_seen(db, evaluator.id, data)


async def changed(db, request):
    await db.commit()
    request.app.state.evaluator_hub.publish()


@http.get("/search", response_model=Snapshot)
async def search_status(db: Database, identity: CurrentUser):
    return await service.snapshot(db, identity.user.id, identity.session.id)


@http.post("/search/start", response_model=Snapshot, dependencies=[Depends(require_module("evaluator_search"))])
async def start_search(data: StartSearch, db: Database, identity: CurrentUser, request: Request):
    await confirm_current_session(db, identity)
    await service.start(db, identity.user.id, identity.session.id, data)
    await changed(db, request)
    return await service.snapshot(db, identity.user.id, identity.session.id)


@http.post("/search/stop", response_model=Snapshot)
async def stop_search(data: SearchCommand, db: Database, identity: CurrentUser, request: Request):
    await confirm_current_session(db, identity)
    await service.stop(db, identity.user.id, identity.session.id, data.search_id)
    await changed(db, request)
    return await service.snapshot(db, identity.user.id, identity.session.id)


@http.put("/search/location", response_model=Snapshot, dependencies=[Depends(require_module("evaluator_search"))])
async def update_search_location(data: UpdatePosition, db: Database, identity: CurrentUser, request: Request):
    await confirm_current_session(db, identity)
    await service.touch(db, identity.user.id, identity.session.id, data.search_id, data)
    await changed(db, request)
    return await service.snapshot(db, identity.user.id, identity.session.id)


@http.post("/realtime-ticket")
async def realtime_ticket(db: Database, identity: CurrentUser):
    return await service.ticket(db, identity.user.id, identity.session.id)


@http.get("/requests/{request_id}/address", response_model=RequestAddress)
async def evaluator_request_address(request_id: UUID, response: Response, db: Database, identity: CurrentUser):
    address = await service.request_address(db, identity.user.id, identity.session.id, request_id)
    response.headers["Cache-Control"] = "no-store"
    return RequestAddress(address=address)


@http.post("/requests/{request_id}/accept", response_model=Assignment, dependencies=[Depends(require_module("evaluator_search"))])
async def accept_request(request_id: UUID, data: SearchCommand, db: Database, identity: CurrentUser, request: Request):
    await confirm_current_session(db, identity)
    result = await service.accept(db, identity.user.id, identity.session.id, request_id, data.search_id)
    await changed(db, request)
    return result


@http.post("/requests/{request_id}/decline", response_model=Snapshot)
async def decline_request(request_id: UUID, data: SearchCommand, db: Database, identity: CurrentUser, request: Request):
    await confirm_current_session(db, identity)
    await service.decline(db, identity.user.id, identity.session.id, request_id, data.search_id)
    await changed(db, request)
    return await service.snapshot(db, identity.user.id, identity.session.id)


class OfferAnswerInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=20, max_length=2048)
    accept: bool


@http.post("/offer-answers", response_model=OfferAnswer, dependencies=[Depends(require_module("evaluator_search"))])
async def answer_offer_card(data: OfferAnswerInput, db: Database, request: Request):
    """Responde desde la pantalla bloqueada. El permiso es el token que viajó en la tarjeta, no la sesión."""
    result = await answer_offer(db, data.token, data.accept)
    await changed(db, request)
    return result


@router.websocket("/realtime")
async def realtime(websocket: WebSocket):
    await serve(websocket)


router.include_router(http)
