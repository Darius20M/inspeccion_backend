from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.auth.repositories.authentication import audit
from app.modules.bookings.models.booking import Booking
from app.modules.companies.services.company import company_access
from app.modules.inspections.models.rating import InspectionRating
from app.modules.requests.models.inspection_request import InspectionRequest


async def reply_review(db: AsyncSession, company_id: UUID, booking_id: UUID, actor_id: UUID, reply: str | None) -> None:
    """The answer sits under the review, so there is none when the customer kept the comment private."""
    await company_access(db, company_id, actor_id, permission="reviews", lock=True)
    rating = await db.scalar(select(InspectionRating).join(Booking, Booking.id == InspectionRating.booking_id).join(
        InspectionRequest, InspectionRequest.id == Booking.request_id).where(
        InspectionRating.booking_id == booking_id, InspectionRequest.company_id == company_id).with_for_update(of=InspectionRating))
    if rating is None:
        raise HTTPException(404, detail={"code": "REVIEW_NOT_FOUND"})
    if reply and (not rating.publish_comment or rating.hidden_at):
        raise HTTPException(409, detail={"code": "REVIEW_NOT_PUBLIC"})
    rating.reply, rating.replied_at = reply, now() if reply else None
    audit(db, "company_review_replied" if reply else "company_review_reply_removed", actor_id, booking_id)
