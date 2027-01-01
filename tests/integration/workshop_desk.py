"""Stands in for the workshops' own space, which does not exist yet: the services are ready, no public route uses them."""
from uuid import UUID

from fastapi import APIRouter

from app.api.dependencies import Database
from app.main import app
from app.modules.notifications.services.push import enqueue_push
from app.modules.workshops.routers.admin import Admin
from app.modules.workshops.schemas.workshop import (
    AdminQuoteView,
    AnswerInput,
    ImageLink,
    MessageInput,
    MessagesRead,
    ProgressInput,
    WorkshopAdminView,
    WorkshopImageInput,
    WorkshopInput,
)
from app.modules.workshops.services import operations, requests

router = APIRouter(prefix="/api/v1/test-desk")
QUOTE = "/quotes/{quote_id}"


@router.post("/workshops", status_code=201, response_model=WorkshopAdminView)
async def create_workshop(data: WorkshopInput, db: Database, actor: Admin):
    return await operations.admin_view(db, await operations.save_workshop(db, actor, data))


@router.post("/workshops/{workshop_id}/images", status_code=201, response_model=ImageLink)
async def add_workshop_image(workshop_id: UUID, data: WorkshopImageInput, db: Database, actor: Admin):
    return await operations.add_image(db, workshop_id, actor, data)


@router.post(QUOTE + "/seen", response_model=AdminQuoteView)
async def mark_quote_seen(quote_id: UUID, db: Database, _: Admin):
    return await operations.mark_seen(db, quote_id)


@router.put(QUOTE, response_model=AdminQuoteView)
async def answer_quote(quote_id: UUID, data: AnswerInput, db: Database, actor: Admin):
    return await operations.answer(db, quote_id, actor, data)


@router.post(QUOTE + "/progress", response_model=AdminQuoteView)
async def advance_visit(quote_id: UUID, data: ProgressInput, db: Database, actor: Admin):
    return await operations.advance(db, quote_id, actor, data.step)


@router.post(QUOTE + "/messages", status_code=201, response_model=AdminQuoteView)
async def reply_customer(quote_id: UUID, data: MessageInput, db: Database, _: Admin):
    row = await operations.locked_quote(db, quote_id)
    message = await requests.write_message(db, row[0], row[1], data, from_customer=False)
    await enqueue_push(db, {row[1].customer_id}, "workshop_message", row[1].id, event_id=message.id)
    return await operations.quote_view(db, *row)


@router.post(QUOTE + "/messages/read", status_code=204)
async def read_customer_messages(quote_id: UUID, data: MessagesRead, db: Database, _: Admin):
    await operations.mark_messages_read(db, quote_id, data.message_id)


app.include_router(router)
