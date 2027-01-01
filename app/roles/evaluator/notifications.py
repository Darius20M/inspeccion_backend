from datetime import datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import DateTime, Integer, String, case, cast, func, literal, null, select, union_all
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.auth.schemas.authentication import Input
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.journey import BookingMessage
from app.modules.bookings.models.reschedule import BookingReschedule
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.checkout.repositories.customer_confirmation import awaiting_customer_confirmation
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.evaluators.models.notification import EvaluatorNotificationReceipt
from app.modules.inspections.models.inspection import Inspection
from app.modules.inspections.models.rating import InspectionRating
from app.modules.pricing.models.rate import Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.repositories.inspection_request import assigned_evaluator_access

RATING_NOTICE_AGE = timedelta(days=14)

NoticeKey = Annotated[str, StringConstraints(
    max_length=64, pattern=(
        r"^(evaluator-approved|mfa-enabled|mfa-suggested|verified-[0-9TtZz:+.\-]{10,45}|"
        r"(booking|message|cancelled|rescheduled|rating)-[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12})$"
    ),
)]


class ReadNotifications(Input):
    keys: Annotated[list[NoticeKey], Field(min_length=1, max_length=50)]


class AppointmentNotice(BaseModel):
    id: UUID
    confirmed_at: datetime
    starts_at: datetime


class BookingNotice(BaseModel):
    key: str
    booking_id: UUID
    kind: Literal["message", "cancelled", "rescheduled", "rating"]
    created_at: datetime
    starts_at: datetime | None
    open_chat: bool
    preview: str | None
    stars: int | None = None


class EvaluatorNotifications(BaseModel):
    account_seen: list[str]
    appointments: list[AppointmentNotice]
    appointment_count: int
    events: list[BookingNotice]
    event_count: int


async def require_evaluator(db: AsyncSession, evaluator_id: UUID) -> None:
    profile = await db.get(EvaluatorProfile, evaluator_id)
    if profile is None or profile.status != "approved":
        raise HTTPException(403, detail={"code": "APPROVED_EVALUATOR_REQUIRED"})


async def read_notifications(db: AsyncSession, evaluator_id: UUID, *, include_ratings: bool = False) -> EvaluatorNotifications:
    await require_evaluator(db, evaluator_id)
    receipts = EvaluatorNotificationReceipt
    seen = (await db.scalars(select(receipts.notice_key).where(
        receipts.evaluator_id == evaluator_id,
        ~receipts.notice_key.like("booking-%"), ~receipts.notice_key.like("message-%"),
        ~receipts.notice_key.like("cancelled-%"), ~receipts.notice_key.like("rescheduled-%"),
        ~receipts.notice_key.like("rating-%"),
    ))).all()
    seen_booking = select(receipts.notice_key).where(
        receipts.evaluator_id == evaluator_id,
        receipts.notice_key == literal("booking-") + cast(Booking.id, String),
    ).correlate(Booking).exists()
    query = (select(Booking.id, Booking.confirmed_at, CalendarBlock.starts_at, func.count().over())
             .join(InspectionRequest, InspectionRequest.id == Booking.request_id)
             .join(CalendarBlock, CalendarBlock.id == Booking.calendar_block_id)
             .where(assigned_evaluator_access(evaluator_id), InspectionRequest.scheduled_publication.is_(True),
                    ~awaiting_customer_confirmation(InspectionRequest.id), ~seen_booking)
             .order_by(Booking.confirmed_at.desc(), Booking.id.desc()).limit(50))
    rows = (await db.execute(query)).all()
    events, event_count = await unread_booking_events(db, evaluator_id, include_ratings=include_ratings)
    return EvaluatorNotifications(
        account_seen=list(seen), appointment_count=rows[0][3] if rows else 0,
        appointments=[AppointmentNotice(id=key, confirmed_at=confirmed, starts_at=starts)
                      for key, confirmed, starts, _ in rows], events=events, event_count=event_count,
    )


async def unread_booking_events(db: AsyncSession, evaluator_id: UUID, *, include_ratings: bool = False) -> tuple[list[BookingNotice], int]:
    bookings = (select(Booking.id, InspectionRequest.cancelled_at, InspectionRequest.cancelled_by_kind,
                       CalendarBlock.starts_at, Quote.customer_id, Inspection.status.label("report_status"))
                .join(InspectionRequest, InspectionRequest.id == Booking.request_id)
                .join(CalendarBlock, CalendarBlock.id == Booking.calendar_block_id)
                .join(Quote, Quote.id == InspectionRequest.quote_id)
                .outerjoin(Inspection, Inspection.booking_id == Booking.id)
                .where(assigned_evaluator_access(evaluator_id, include_cancelled_live=True),
                       ~awaiting_customer_confirmation(InspectionRequest.id))).cte()
    can_chat = bookings.c.cancelled_at.is_(None) & bookings.c.report_status.is_distinct_from("submitted")
    messages = (select((literal("message-") + cast(BookingMessage.id, String)).label("key"),
                       bookings.c.id.label("booking_id"), literal("message").label("kind"),
                       BookingMessage.created_at.label("created_at"), cast(null(), DateTime(timezone=True)).label("starts_at"),
                       can_chat.label("open_chat"), func.left(BookingMessage.body, 160).label("preview"),
                       cast(null(), Integer).label("stars"))
                .select_from(BookingMessage).join(bookings, BookingMessage.booking_id == bookings.c.id)
                .where(BookingMessage.sender_id == bookings.c.customer_id, BookingMessage.read_at.is_(None)))
    cancellations = select(literal("cancelled-") + cast(bookings.c.id, String), bookings.c.id,
                           literal("cancelled"), bookings.c.cancelled_at, bookings.c.starts_at, literal(False), cast(null(), String),
                           cast(null(), Integer)).where(
        bookings.c.cancelled_by_kind == "customer", bookings.c.cancelled_at.is_not(None),
    )
    reschedules = (select(literal("rescheduled-") + cast(BookingReschedule.id, String), bookings.c.id,
                          literal("rescheduled"), BookingReschedule.created_at, BookingReschedule.starts_at,
                          literal(False), cast(null(), String), cast(null(), Integer))
                   .select_from(BookingReschedule).join(bookings, BookingReschedule.booking_id == bookings.c.id)
                   .where(bookings.c.cancelled_at.is_(None)))
    sources = [messages, cancellations, reschedules]
    if include_ratings:  # Opt-in: earlier app versions do not know this notice.
        sources.append(
            select(literal("rating-") + cast(InspectionRating.booking_id, String), InspectionRating.booking_id,
                   literal("rating"), InspectionRating.created_at, cast(null(), DateTime(timezone=True)), literal(False),
                   case((InspectionRating.hidden_at.is_(None), func.left(InspectionRating.comment, 160))), cast(InspectionRating.stars, Integer))
            .where(InspectionRating.evaluator_id == evaluator_id,
                   InspectionRating.created_at > now() - RATING_NOTICE_AGE))
    events = union_all(*sources).subquery()
    seen = select(EvaluatorNotificationReceipt.notice_key).where(
        EvaluatorNotificationReceipt.evaluator_id == evaluator_id,
        EvaluatorNotificationReceipt.notice_key == events.c.key,
    ).correlate(events).exists()
    query = (select(*events.c, func.count().over().label("total")).where(~seen)
             .order_by(events.c.created_at.desc(), events.c.key.desc()).limit(50))
    rows = (await db.execute(query)).mappings().all()
    return [BookingNotice.model_validate(row) for row in rows], rows[0]["total"] if rows else 0


async def mark_seen(db: AsyncSession, evaluator_id: UUID, data: ReadNotifications) -> None:
    await require_evaluator(db, evaluator_id)
    timestamp = now()
    receipts = [{"evaluator_id": evaluator_id, "notice_key": key, "seen_at": timestamp} for key in set(data.keys)]
    await db.execute(insert(EvaluatorNotificationReceipt).values(receipts).on_conflict_do_nothing())
