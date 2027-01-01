from datetime import UTC
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select, true
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.security import now
from app.modules.auth.repositories.authentication import audit
from app.modules.bookings.models.booking import Booking
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.checkout.repositories.customer_confirmation import awaiting_customer_confirmation
from app.modules.inspections.models.inspection import Inspection
from app.modules.inspections.models.rating import InspectionRating
from app.modules.inspections.schemas.rating import EvaluatorRatingView, InspectionRatingInput, InspectionRatingView
from app.modules.companies.services.alerts import LOW_RATING, alert_booking_company
from app.modules.notifications.services.push import enqueue_push
from app.modules.pricing.models.rate import Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.repositories.inspection_request import request_records


async def booking_rating_statuses(db: AsyncSession, booking_ids: list[UUID]) -> dict[UUID, int | None]:
    if not booking_ids:
        return {}
    query = (
        select(Booking.id, InspectionRating.stars).select_from(Booking)
        .join(Inspection, Inspection.booking_id == Booking.id)
        .join(CalendarBlock, CalendarBlock.id == Booking.calendar_block_id)
        .outerjoin(InspectionRating, InspectionRating.booking_id == Booking.id)
        .where(Booking.id.in_(booking_ids), Inspection.status == "submitted", CalendarBlock.status == "completed")
    )
    return {booking_id: stars for booking_id, stars in (await db.execute(query)).all()}


async def rating_recipient(db: AsyncSession, booking_id: UUID, customer_id: UUID) -> UUID:
    query = (
        request_records().with_only_columns(InspectionRequest.status, CalendarBlock.status, CalendarBlock.evaluator_id)
        .add_columns(Inspection.status)
        .outerjoin(Inspection, Inspection.booking_id == Booking.id)
        .where(Booking.id == booking_id, Quote.customer_id == customer_id,
               ~awaiting_customer_confirmation(InspectionRequest.id))
    )
    result = (await db.execute(query)).one_or_none()
    if result is None:
        raise HTTPException(404, detail={"code": "BOOKING_NOT_FOUND"})
    request_status, block_status, evaluator_id, inspection_status = result
    if request_status != "confirmed" or block_status != "completed" or inspection_status != "submitted" or evaluator_id == customer_id:
        raise HTTPException(409, detail={"code": "INSPECTION_RATING_UNAVAILABLE"})
    return evaluator_id


def rating_view(rating: InspectionRating) -> InspectionRatingView:
    return InspectionRatingView(stars=rating.stars, comment=rating.comment,
                                publish_comment=rating.publish_comment, created_at=rating.created_at.astimezone(UTC))


async def submit_rating(db: AsyncSession, booking_id: UUID, customer_id: UUID, data: InspectionRatingInput):
    evaluator_id = await rating_recipient(db, booking_id, customer_id)
    statement = (
        insert(InspectionRating)
        .values(booking_id=booking_id, evaluator_id=evaluator_id, stars=data.stars, comment=data.comment,
                publish_comment=data.publish_comment, created_at=now())
        .on_conflict_do_nothing(index_elements=[InspectionRating.booking_id])
        .returning(InspectionRating)
    )
    created = await db.scalar(statement)
    if created is not None:
        audit(db, "inspection_rating_submitted", customer_id, booking_id)
        await enqueue_push(db, {evaluator_id}, "rating", booking_id)
        if data.stars <= LOW_RATING:
            await alert_booking_company(db, booking_id, "review", "company_review")
        return rating_view(created), True
    existing = await db.get_one(InspectionRating, booking_id, with_for_update=True)
    if (existing.stars, existing.comment) != (data.stars, data.comment):
        raise HTTPException(409, detail={"code": "INSPECTION_RATING_ALREADY_SUBMITTED"})
    if "publish_comment" in data.model_fields_set:
        existing.publish_comment = data.publish_comment
    return rating_view(existing), False


async def evaluator_rating_summary(db: AsyncSession, evaluator_id: UUID) -> dict:
    scope = InspectionRating.evaluator_id == evaluator_id
    totals = select(func.count().label("count"), func.avg(InspectionRating.stars).label("average")).where(scope).subquery()
    newest = (select(InspectionRating).where(scope, InspectionRating.comment.is_not(None))
              .order_by(InspectionRating.created_at.desc(), InspectionRating.booking_id.desc()).limit(5).subquery())
    comment = aliased(InspectionRating, newest)
    query = (select(totals.c.count, totals.c.average, comment).select_from(totals).outerjoin(comment, true())
             .order_by(comment.created_at.desc(), comment.booking_id.desc()))
    rows = (await db.execute(query)).all()
    count, average, _ = rows[0]
    recent = (await db.scalars(select(InspectionRating).where(scope)
                              .order_by(InspectionRating.created_at.desc(), InspectionRating.booking_id.desc()).limit(5))).all()
    return {"count": count, "average": float(average) if average is not None else None,
            "recent_comments": [rating_view(rating) for _, _, rating in rows if rating is not None],
            "recent_ratings": [EvaluatorRatingView(booking_id=rating.booking_id, **rating_view(rating).model_dump())
                               for rating in recent]}
