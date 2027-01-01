"""Problemas que la empresa le reporta a Chequeao sobre una de sus citas."""
from base64 import b64encode
from datetime import timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.config import get_settings
from app.core.security import now
from app.modules.auth.repositories.authentication import audit
from app.modules.auth.services.otp import enqueue
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.support_case import BookingSupportCase
from app.modules.companies.schemas.workspace import CompanySupportInput
from app.modules.companies.services.alerts import alert_managers
from app.modules.notifications.services.push import company_push_users
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.storage.models.private_image import SupportCasePhoto
from app.modules.storage.services.profile_photo import sanitize_image
from app.modules.users.models.user import User


async def company_booking(db: AsyncSession, company_id: UUID, request_id: UUID) -> UUID:
    booking_id = await db.scalar(select(Booking.id).join(InspectionRequest, InspectionRequest.id == Booking.request_id).where(
        InspectionRequest.id == request_id, InspectionRequest.company_id == company_id))
    if booking_id is None:
        raise HTTPException(404, detail={"code": "BOOKING_NOT_FOUND"})
    return booking_id


async def company_cases(db: AsyncSession, company_id: UUID, request_id: UUID) -> list[BookingSupportCase]:
    booking_id = await company_booking(db, company_id, request_id)
    return list(await db.scalars(select(BookingSupportCase).where(
        BookingSupportCase.booking_id == booking_id, BookingSupportCase.company_id == company_id,
    ).order_by(BookingSupportCase.created_at.desc(), BookingSupportCase.id.desc()).limit(20)))


async def open_case(db: AsyncSession, company_id: UUID, request_id: UUID, actor_id: UUID, data: CompanySupportInput) -> BookingSupportCase:
    booking_id = await company_booking(db, company_id, request_id)
    pictures = [await run_in_threadpool(sanitize_image, photo, "SUPPORT_PHOTO_INVALID", size=1600) for photo in data.photos]
    created = await db.scalar(insert(BookingSupportCase).values(
        id=data.id, booking_id=booking_id, company_id=company_id, category=data.category, description=data.description, created_at=now(),
    ).on_conflict_do_nothing(index_elements=[BookingSupportCase.id]).returning(BookingSupportCase))
    if created is None:
        previous = await db.get_one(BookingSupportCase, data.id)
        if (previous.booking_id, previous.company_id, previous.category, previous.description) != (
                booking_id, company_id, data.category, data.description):
            raise HTTPException(409, detail={"code": "BOOKING_SUPPORT_REQUEST_CONFLICT"})
        return previous
    db.add_all(SupportCasePhoto(case_id=created.id, data=picture, created_at=now()) for picture in pictures)
    audit(db, "booking_support_created", actor_id, created.id)
    return created


async def case_photos(db: AsyncSession, case_id: UUID) -> list[str]:
    rows = await db.scalars(select(SupportCasePhoto.data).where(SupportCasePhoto.case_id == case_id)
                            .order_by(SupportCasePhoto.created_at, SupportCasePhoto.id))
    return [b64encode(data).decode("ascii") for data in rows]


async def answer_company_case(db: AsyncSession, case: BookingSupportCase) -> None:
    """The answer reaches the managers in their notices, on the phone and by email."""
    await alert_managers(db, case.company_id, "support", "company_support", case.id)
    settings = get_settings()
    if settings.mail_encryption_key and settings.smtp_from:
        managers = await company_push_users(db, case.company_id, "support")
        for email in await db.scalars(select(User.email).where(User.id.in_(managers))):
            enqueue(db, email, "Respondimos tu caso", f"El equipo de CHEQUEAO respondió el caso de tu empresa:\n\n{case.response}",
                    now() + timedelta(days=2))
