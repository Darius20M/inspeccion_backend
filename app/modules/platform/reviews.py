from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import StrictBool, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import aliased

from app.api.dependencies import Database
from app.core.security import now
from app.modules.auth.repositories.authentication import audit
from app.modules.auth.schemas.authentication import Input, Reason
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import PlatformAdmin, auth_ip_budget
from app.modules.bookings.models.booking import Booking
from app.modules.inspections.models.rating import InspectionRating
from app.modules.platform.bookings import matches
from app.modules.platform.search import normalize
from app.modules.pricing.models.rate import Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.users.models.user import User

router = APIRouter(tags=["platform administration"], dependencies=[Depends(auth_ip_budget)])


class Visibility(Input):
    hidden: StrictBool
    reason: Reason | None = None

    @model_validator(mode="after")
    def explain_hiding(self):
        if self.hidden and self.reason is None:
            raise ValueError("Hiding a review needs a reason")
        return self


@router.get("/admin/control/reviews")
async def list_reviews(
    db: Database, identity: PlatformAdmin, stars: Annotated[int | None, Query(ge=1, le=5)] = None, hidden: bool | None = None,
    commented: bool = False, evaluator_id: UUID | None = None, q: Annotated[str, Query(max_length=120)] = "",
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0, limit: Annotated[int, Query(ge=1, le=100)] = 20,
):
    customer, evaluator = aliased(User), aliased(User)
    query = (select(InspectionRating, customer.full_name, evaluator.full_name, InspectionRequest.id, InspectionRequest.provider_name)
             .join(Booking, Booking.id == InspectionRating.booking_id)
             .join(InspectionRequest, InspectionRequest.id == Booking.request_id)
             .join(Quote, Quote.id == InspectionRequest.quote_id)
             .join(customer, customer.id == Quote.customer_id).join(evaluator, evaluator.id == InspectionRating.evaluator_id))
    if evaluator_id:
        query = query.where(InspectionRating.evaluator_id == evaluator_id)
    if words := normalize(q).split():
        query = query.where(matches(words, customer.full_name, evaluator.full_name, InspectionRequest.provider_name, InspectionRating.comment))
    if stars:
        query = query.where(InspectionRating.stars == stars)
    if commented:
        query = query.where(InspectionRating.comment.is_not(None))
    if hidden is not None:
        query = query.where(InspectionRating.hidden_at.is_not(None) if hidden else InspectionRating.hidden_at.is_(None))
    total, average = (await db.execute(query.with_only_columns(func.count(), func.avg(InspectionRating.stars)))).one()
    rows = await db.execute(query.order_by(InspectionRating.created_at.desc(), InspectionRating.booking_id).offset(offset).limit(limit))
    return {"total": total, "average": float(average) if average is not None else None, "items": [{
        "booking_id": rating.booking_id, "request_id": request_id, "stars": rating.stars, "comment": rating.comment,
        "published": rating.publish_comment, "hidden": rating.hidden_at is not None, "reply": rating.reply,
        "created_at": rating.created_at, "customer": author, "evaluator": person, "evaluator_id": rating.evaluator_id, "provider": provider,
    } for rating, author, person, request_id, provider in rows]}


@router.put("/admin/control/reviews/{booking_id}")
async def change_review(booking_id: UUID, data: Visibility, db: Database, identity: PlatformAdmin):
    actor = await confirm_current_session(db, identity)
    rating = await db.get(InspectionRating, booking_id, with_for_update=True)
    if rating is None or rating.comment is None:
        raise HTTPException(404, detail={"code": "REVIEW_NOT_FOUND"})
    if data.hidden != (rating.hidden_at is not None):
        rating.hidden_at = now() if data.hidden else None
        audit(db, "review_hidden" if data.hidden else "review_shown", actor.id, booking_id, data.reason)
    return {"hidden": data.hidden}
