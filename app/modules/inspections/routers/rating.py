from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response

from app.api.dependencies import Database
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.inspections.models.rating import InspectionRating
from app.modules.inspections.schemas.rating import EvaluatorRatingSummary, InspectionRatingInput, InspectionRatingView
from app.modules.inspections.services.rating import evaluator_rating_summary, rating_recipient, rating_view, submit_rating
from app.modules.pricing.services.quote import require_customer

router = APIRouter(tags=["inspection ratings"], dependencies=[Depends(auth_ip_budget)])


@router.get("/bookings/{booking_id}/inspection-rating", response_model=InspectionRatingView | None)
async def read_inspection_rating(booking_id: UUID, db: Database, identity: CurrentUser):
    customer = identity.user.id
    await require_customer(db, customer)
    await rating_recipient(db, booking_id, customer)
    rating = await db.get(InspectionRating, booking_id)
    return rating_view(rating) if rating else None


@router.put("/bookings/{booking_id}/inspection-rating", status_code=201, response_model=InspectionRatingView,
            responses={200: {"description": "Previously submitted with the same values"}})
async def save_inspection_rating(booking_id: UUID, data: InspectionRatingInput, db: Database,
                                 identity: CurrentUser, response: Response):
    customer = await confirm_current_session(db, identity)
    await require_customer(db, customer.id)
    rating, created = await submit_rating(db, booking_id, customer.id, data)
    if not created:
        response.status_code = 200
    return rating


@router.get("/me/evaluator/inspection-ratings", response_model=EvaluatorRatingSummary)
async def read_evaluator_rating_summary(db: Database, identity: CurrentUser):
    evaluator = await db.get(EvaluatorProfile, identity.user.id)
    if evaluator is None or evaluator.status != "approved":
        raise HTTPException(403, detail={"code": "APPROVED_EVALUATOR_REQUIRED"})
    return await evaluator_rating_summary(db, identity.user.id)
