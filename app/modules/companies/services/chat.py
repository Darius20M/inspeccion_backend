"""La empresa en la conversación de cada cita con su cliente."""
from base64 import b64encode
from dataclasses import dataclass
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer
from starlette.concurrency import run_in_threadpool

from app.core.security import now
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.journey import BookingJourney, BookingMessage
from app.modules.bookings.schemas.journey import ChatMessageView
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.checkout.repositories.activity_vehicles import appointment_vehicles
from app.modules.companies.models.workspace import CompanyChatRead
from app.modules.companies.schemas.workspace import CompanyMessageInput, Conversation
from app.modules.companies.services.planning import visit_state
from app.modules.inspections.models.inspection import Inspection
from app.modules.memberships.models.membership import CompanyMembership
from app.modules.notifications.services.push import enqueue_push
from app.modules.pricing.models.rate import Quote
from app.modules.providers.models.provider import Provider
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.storage.models.private_image import BookingMessagePhoto
from app.modules.storage.services.profile_photo import sanitize_image
from app.modules.users.models.user import CustomerProfile, User

CONVERSATIONS = 60


@dataclass
class ChatBooking:
    booking_id: UUID
    company_id: UUID | None
    customer_id: UUID
    evaluator_id: UUID
    open: bool


async def chat_booking(db: AsyncSession, company_id: UUID, booking_id: UUID) -> ChatBooking:
    row = (await db.execute(
        select(Quote.customer_id, CalendarBlock.evaluator_id, InspectionRequest.status, Inspection.status.label("inspection"))
        .select_from(Booking).join(InspectionRequest, InspectionRequest.id == Booking.request_id)
        .join(Quote, Quote.id == InspectionRequest.quote_id).join(CalendarBlock, CalendarBlock.id == Booking.calendar_block_id)
        .outerjoin(Inspection, Inspection.booking_id == Booking.id)
        .where(Booking.id == booking_id, InspectionRequest.company_id == company_id))).one_or_none()
    if row is None:
        raise HTTPException(404, detail={"code": "BOOKING_NOT_FOUND"})
    return ChatBooking(booking_id, company_id, row.customer_id, row.evaluator_id, row.status == "confirmed" and row.inspection != "submitted")


async def message_views(db: AsyncSession, booking: ChatBooking, rows: list[BookingMessage]) -> list[ChatMessageView]:
    """Adds who speaks for the company and which messages carry a photo."""
    others = {row.sender_id for row in rows} - {booking.customer_id, booking.evaluator_id}
    managers: set[UUID] = set()
    name = None
    if others and booking.company_id:
        managers = set(await db.scalars(select(CompanyMembership.user_id).where(
            CompanyMembership.company_id == booking.company_id, CompanyMembership.user_id.in_(others))))
        name = await db.scalar(select(Provider.display_name).where(Provider.company_id == booking.company_id))
    photos = set(await db.scalars(select(BookingMessagePhoto.message_id).where(BookingMessagePhoto.message_id.in_([row.id for row in rows]))))
    return [ChatMessageView(id=row.id, sender_id=row.sender_id, body=row.body, created_at=row.created_at, read_at=row.read_at,
                            company_name=name if row.sender_id in managers else None, from_customer=row.sender_id == booking.customer_id,
                            has_photo=row.id in photos) for row in rows]


async def latest_messages(db: AsyncSession, booking: ChatBooking) -> list[ChatMessageView]:
    rows = await db.scalars(select(BookingMessage).where(BookingMessage.booking_id == booking.booking_id)
                            .order_by(BookingMessage.created_at.desc(), BookingMessage.id.desc()).limit(100))
    return await message_views(db, booking, list(reversed(list(rows))))


async def message_photo(db: AsyncSession, booking_id: UUID, message_id: UUID) -> dict[str, str]:
    row = await db.scalar(select(BookingMessagePhoto).options(undefer(BookingMessagePhoto.data)).join(
        BookingMessage, BookingMessage.id == BookingMessagePhoto.message_id).where(
        BookingMessage.id == message_id, BookingMessage.booking_id == booking_id))
    if row is None:
        raise HTTPException(404, detail={"code": "MESSAGE_PHOTO_NOT_FOUND"})
    return {"photo": b64encode(row.data).decode("ascii")}


async def save_message(db: AsyncSession, booking_id: UUID, sender_id: UUID, body: str, photo: str | None) -> BookingMessage:
    picture = await run_in_threadpool(sanitize_image, photo, "MESSAGE_PHOTO_INVALID", size=1400) if photo else None
    row = BookingMessage(booking_id=booking_id, sender_id=sender_id, body=body or "Foto", created_at=now())
    db.add(row)
    await db.flush()
    if picture:
        db.add(BookingMessagePhoto(message_id=row.id, data=picture))
        await db.flush()
    return row


async def mark_read(db: AsyncSession, booking_id: UUID) -> None:
    read = insert(CompanyChatRead).values(booking_id=booking_id, read_at=now())
    await db.execute(read.on_conflict_do_update(index_elements=[CompanyChatRead.booking_id], set_={"read_at": read.excluded.read_at}))


async def send_company_message(db: AsyncSession, company_id: UUID, booking_id: UUID, actor_id: UUID, data: CompanyMessageInput) -> ChatMessageView:
    booking = await chat_booking(db, company_id, booking_id)
    if not booking.open:
        raise HTTPException(409, detail={"code": "BOOKING_CHAT_CLOSED"})
    row = await save_message(db, booking_id, actor_id, data.body, data.photo)
    await mark_read(db, booking_id)
    await enqueue_push(db, {booking.customer_id}, "customer_message", booking_id, event_id=row.id)
    return (await message_views(db, booking, [row]))[0]


async def conversations(db: AsyncSession, company_id: UUID) -> list[Conversation]:
    """Those with messages, and the open appointments the company may want to write about."""
    last = select(BookingMessage).where(BookingMessage.booking_id == Booking.id).order_by(
        BookingMessage.created_at.desc(), BookingMessage.id.desc()).limit(1).correlate(Booking).lateral()
    unread = select(func.count(BookingMessage.id)).where(
        BookingMessage.booking_id == Booking.id, BookingMessage.sender_id == Quote.customer_id,
        BookingMessage.created_at > func.coalesce(CompanyChatRead.read_at, func.to_timestamp(0)),
    ).correlate(Booking, Quote, CompanyChatRead).scalar_subquery()
    at = func.coalesce(last.c.created_at, Booking.confirmed_at)
    photo = select(BookingMessagePhoto.message_id).where(BookingMessagePhoto.message_id == last.c.id).correlate(last).exists()
    customer = User.__table__.alias("customer")
    rows = (await db.execute(
        select(Booking.id, Booking.evaluator_name, InspectionRequest.id.label("request_id"), InspectionRequest.status, Quote.id.label("quote_id"),
               customer.c.full_name, func.coalesce(customer.c.phone, CustomerProfile.phone).label("phone"),
               BookingJourney, Inspection.status.label("inspection"), last.c.body, at.label("at"), unread.label("unread"), photo.label("photo"))
        .select_from(Booking).join(InspectionRequest, InspectionRequest.id == Booking.request_id).join(Quote, Quote.id == InspectionRequest.quote_id)
        .join(customer, customer.c.id == Quote.customer_id).outerjoin(CustomerProfile, CustomerProfile.user_id == customer.c.id)
        .outerjoin(BookingJourney, BookingJourney.booking_id == Booking.id).outerjoin(Inspection, Inspection.booking_id == Booking.id)
        .outerjoin(CompanyChatRead, CompanyChatRead.booking_id == Booking.id).outerjoin(last, last.c.booking_id == Booking.id)
        .where(InspectionRequest.company_id == company_id, last.c.id.is_not(None) | (
            (InspectionRequest.status == "confirmed") & func.coalesce(Inspection.status != "submitted", True)))
        .order_by(at.desc(), Booking.id).limit(CONVERSATIONS))).all()
    vehicles = await appointment_vehicles(db, [row.quote_id for row in rows])
    return [Conversation(
        booking_id=row.id, request_id=row.request_id, customer_name=row.full_name, customer_phone=row.phone, evaluator_name=row.evaluator_name,
        vehicle_description=vehicles.get(row.quote_id, {}).get("vehicle_description"),
        state=visit_state(row.status, row.BookingJourney, row.inspection), open=row.status == "confirmed" and row.inspection != "submitted",
        last_body=row.body, last_photo=row.photo, last_at=row.at, unread=row.unread) for row in rows]
