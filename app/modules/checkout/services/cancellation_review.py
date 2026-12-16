from datetime import timedelta
from typing import Annotated
from uuid import UUID

from fastapi import HTTPException
from pydantic import StringConstraints
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.auth.repositories.authentication import audit
from app.modules.auth.schemas.authentication import Input
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.journey import BookingJourney
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.inspections.models.inspection import Inspection
from app.modules.requests.models.inspection_request import InspectionRequest


class ReviewDecision(Input):
    excused: bool
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=250)]


async def evaluator_history(db: AsyncSession, evaluator_id: UUID) -> dict:
    rows = (await db.execute(
        select(Booking, InspectionRequest, BookingJourney, Inspection.started_at)
        .join(CalendarBlock, CalendarBlock.id == Booking.calendar_block_id)
        .join(InspectionRequest, InspectionRequest.id == Booking.request_id)
        .outerjoin(BookingJourney, BookingJourney.booking_id == Booking.id)
        .outerjoin(Inspection, Inspection.booking_id == Booking.id)
        .where(CalendarBlock.evaluator_id == evaluator_id)
        .order_by(Booking.confirmed_at.desc(), Booking.id.desc()).limit(30)
    )).all()
    entries = []
    for booking, request, journey, inspection_started_at in rows:
        if request.cancelled_by_kind not in {"evaluator", "company"} or not request.cancelled_at:
            continue
        early = request.cancelled_at < booking.confirmed_at + timedelta(minutes=2)
        if inspection_started_at:
            phase = "inspection_started"
        elif journey and journey.arrived_at:
            phase = "arrived"
        elif journey and journey.departed_at:
            phase = "en_route"
        else:
            phase = "assigned"
        excused = bool(request.cancellation_review and request.cancellation_review["excused"])
        counts = request.cancelled_by_kind == "evaluator" and not excused and (not early or phase != "assigned")
        entries.append({"request_id": request.id, "at": request.cancelled_at, "reason": request.cancellation_reason,
                        "actor": request.cancelled_by_kind, "phase": phase, "counts": counts,
                        "requires_review": phase in {"arrived", "inspection_started"} and request.cancellation_review is None,
                        "review": request.cancellation_review})
    total = len(rows)
    counted = sum(entry["counts"] for entry in entries)
    rate = counted / total if total else 0
    recommendation = ("insufficient_sample" if total < 10 else "review_suspension" if rate > .20 else
                      "review_priority" if rate > .10 else "warning" if rate > .05 else "normal")
    return {"accepted": total, "counted": counted, "rate": rate, "recommendation": recommendation, "cancellations": entries}


async def record_review(db: AsyncSession, request_id: UUID, actor_id: UUID, data: ReviewDecision) -> None:
    request = await db.get(InspectionRequest, request_id, with_for_update=True)
    if request is None or request.cancelled_by_kind not in {"evaluator", "company"}:
        raise HTTPException(404, detail={"code": "CANCELLATION_NOT_FOUND"})
    request.cancellation_review = {**data.model_dump(), "at": now().isoformat(), "actor_id": str(actor_id)}
    audit(db, "provider_cancellation_reviewed", actor_id, request_id)
