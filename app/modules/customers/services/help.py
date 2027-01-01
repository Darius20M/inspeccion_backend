from base64 import b64encode
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.security import now
from app.modules.auth.repositories.authentication import audit
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.support_case import BookingSupportCase
from app.modules.customers.models.customer import HelpCase, HelpCasePhoto
from app.modules.customers.schemas.customer import AdminHelpCaseView, HelpCaseInput, HelpCaseView
from app.modules.notifications.services.push import enqueue_push
from app.modules.pricing.models.rate import Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.storage.models.private_image import SupportCasePhoto
from app.modules.storage.services.profile_photo import sanitize_image
from app.modules.users.models.user import User

SHOWN = 50


def view(case: HelpCase | BookingSupportCase, photos: int) -> HelpCaseView:
    return HelpCaseView(id=case.id, booking_id=getattr(case, "booking_id", None), category=case.category, description=case.description,
                        created_at=case.created_at, resolved_at=case.resolved_at, response=case.response, photos=photos)


async def open_case(db: AsyncSession, customer_id: UUID, data: HelpCaseInput) -> HelpCaseView:
    """One about an appointment goes to the same place as those opened from it."""
    pictures = [await run_in_threadpool(sanitize_image, photo, "SUPPORT_PHOTO_INVALID", size=1600) for photo in data.photos]
    values = {"id": data.id, "category": data.category, "description": data.description, "created_at": now()}
    model, photo, owner = ((BookingSupportCase, SupportCasePhoto, {"booking_id": data.booking_id}) if data.booking_id
                           else (HelpCase, HelpCasePhoto, {"customer_id": customer_id}))
    created = await db.scalar(insert(model).values(**values, **owner).on_conflict_do_nothing(index_elements=[model.id]).returning(model))
    if created is None:
        previous = await db.get_one(model, data.id)
        if (previous.category, previous.description) != (data.category, data.description) or any(
                getattr(previous, key) != value for key, value in owner.items()):
            raise HTTPException(409, detail={"code": "BOOKING_SUPPORT_REQUEST_CONFLICT"})
        return view(previous, len(pictures))
    db.add_all(photo(case_id=created.id, data=picture, created_at=now()) for picture in pictures)
    audit(db, "booking_support_created" if data.booking_id else "help_case_created", customer_id, created.id)
    return view(created, len(pictures))


async def own_cases(db: AsyncSession, customer_id: UUID) -> list[HelpCaseView]:
    general = select(HelpCase, select(func.count()).where(HelpCasePhoto.case_id == HelpCase.id).correlate(HelpCase).scalar_subquery()).where(
        HelpCase.customer_id == customer_id).order_by(HelpCase.created_at.desc()).limit(SHOWN)
    about_visits = (select(BookingSupportCase, select(func.count()).where(SupportCasePhoto.case_id == BookingSupportCase.id)
                           .correlate(BookingSupportCase).scalar_subquery())
                    .join(Booking, Booking.id == BookingSupportCase.booking_id).join(InspectionRequest, InspectionRequest.id == Booking.request_id)
                    .join(Quote, Quote.id == InspectionRequest.quote_id)
                    .where(Quote.customer_id == customer_id, BookingSupportCase.company_id.is_(None))
                    .order_by(BookingSupportCase.created_at.desc()).limit(SHOWN))
    rows = [*(await db.execute(general)).tuples(), *(await db.execute(about_visits)).tuples()]
    return sorted((view(case, photos) for case, photos in rows), key=lambda item: item.created_at, reverse=True)[:SHOWN]


async def admin_cases(db: AsyncSession, status: str | None, offset: int, limit: int) -> tuple[list[AdminHelpCaseView], int]:
    query = select(HelpCase, User.full_name).join(User, User.id == HelpCase.customer_id)
    if status:
        query = query.where(HelpCase.resolved_at.is_(None) if status == "open" else HelpCase.resolved_at.is_not(None))
    total = await db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = (await db.execute(query.order_by(HelpCase.created_at.desc(), HelpCase.id).offset(offset).limit(limit))).tuples().all()
    counts = dict((await db.execute(select(HelpCasePhoto.case_id, func.count()).where(
        HelpCasePhoto.case_id.in_([case.id for case, _ in rows])).group_by(HelpCasePhoto.case_id))).tuples().all())
    return [AdminHelpCaseView(**view(case, counts.get(case.id, 0)).model_dump(), customer_id=case.customer_id, customer_name=name)
            for case, name in rows], total


async def admin_photos(db: AsyncSession, case_id: UUID) -> list[str]:
    rows = await db.scalars(select(HelpCasePhoto.data).where(HelpCasePhoto.case_id == case_id).order_by(HelpCasePhoto.created_at, HelpCasePhoto.id))
    return [b64encode(data).decode("ascii") for data in rows]


async def answer(db: AsyncSession, case_id: UUID, actor_id: UUID, response: str) -> HelpCaseView:
    case = await db.get(HelpCase, case_id, with_for_update=True)
    if case is None:
        raise HTTPException(404, detail={"code": "BOOKING_SUPPORT_NOT_FOUND"})
    if case.resolved_at is None:
        case.response, case.resolved_at = response, now()
        audit(db, "help_case_resolved", actor_id, case.id)
        await enqueue_push(db, {case.customer_id}, "support_answer", case.id)
    elif case.response != response:
        raise HTTPException(409, detail={"code": "BOOKING_SUPPORT_ALREADY_RESOLVED"})
    return view(case, 0)
