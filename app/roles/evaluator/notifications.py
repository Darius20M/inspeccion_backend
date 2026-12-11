from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import String, cast, func, literal, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.auth.schemas.authentication import Input
from app.modules.bookings.models.booking import Booking
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.checkout.repositories.customer_confirmation import awaiting_customer_confirmation
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.evaluators.models.notification import EvaluatorNotificationReceipt
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.repositories.inspection_request import assigned_evaluator_access

NoticeKey = Annotated[str, StringConstraints(
    max_length=64, pattern=(
        r"^(evaluator-approved|mfa-enabled|mfa-suggested|verified-[0-9TtZz:+.\-]{10,45}|"
        r"booking-[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12})$"
    ),
)]


class ReadNotifications(Input):
    keys: Annotated[list[NoticeKey], Field(min_length=1, max_length=50)]


class AppointmentNotice(BaseModel):
    id: UUID
    confirmed_at: datetime
    starts_at: datetime


class EvaluatorNotifications(BaseModel):
    account_seen: list[str]
    appointments: list[AppointmentNotice]
    appointment_count: int


async def require_evaluator(db: AsyncSession, evaluator_id: UUID) -> None:
    profile = await db.get(EvaluatorProfile, evaluator_id)
    if profile is None or profile.status != "approved":
        raise HTTPException(403, detail={"code": "APPROVED_EVALUATOR_REQUIRED"})


async def read_notifications(db: AsyncSession, evaluator_id: UUID) -> EvaluatorNotifications:
    await require_evaluator(db, evaluator_id)
    receipts = EvaluatorNotificationReceipt
    seen = (await db.scalars(select(receipts.notice_key).where(
        receipts.evaluator_id == evaluator_id, ~receipts.notice_key.like("booking-%"),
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
    return EvaluatorNotifications(account_seen=list(seen), appointment_count=rows[0][3] if rows else 0,
                                  appointments=[AppointmentNotice(id=key, confirmed_at=confirmed, starts_at=starts)
                                                for key, confirmed, starts, _ in rows])


async def mark_seen(db: AsyncSession, evaluator_id: UUID, data: ReadNotifications) -> None:
    await require_evaluator(db, evaluator_id)
    timestamp = now()
    receipts = [{"evaluator_id": evaluator_id, "notice_key": key, "seen_at": timestamp} for key in set(data.keys)]
    await db.execute(insert(EvaluatorNotificationReceipt).values(receipts).on_conflict_do_nothing())
