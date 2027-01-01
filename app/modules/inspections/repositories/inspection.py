from dataclasses import dataclass
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import or_
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.bookings.models.booking import Booking
from app.modules.checkout.repositories.customer_confirmation import awaiting_customer_confirmation
from app.modules.inspections.models.inspection import Inspection
from app.modules.memberships.permissions import holds
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.repositories.inspection_request import (
    RequestRecord,
    assigned_evaluator_access,
    booking_access,
    company_booking_member,
    request_records,
)


@dataclass
class InspectionAccess:
    record: RequestRecord
    inspection: Inspection | None
    assigned: bool


async def inspection_access(
    db: AsyncSession, actor_id: UUID, scope, *, write: bool = False,
) -> InspectionAccess:
    assigned = assigned_evaluator_access(actor_id)
    query = (
        request_records().add_columns(Inspection, assigned.label("assigned"))
        .outerjoin(Inspection, Inspection.booking_id == Booking.id).where(
            Booking.id.is_not(None), ~awaiting_customer_confirmation(InspectionRequest.id), scope,
        )
    )
    if write:
        query = query.where(assigned)
        # Lock the reservation first. Read again so concurrent start, submit
        # and evidence writes are visible after waiting on the same booking.
        key = await db.scalar(query.with_only_columns(InspectionRequest.id).with_for_update(of=InspectionRequest))
        if key is None:
            raise HTTPException(404, detail={"code": "INSPECTION_NOT_FOUND"})
    else:
        # The managers of the company follow what its evaluator records; the customer waits for the delivery.
        query = query.where(booking_access(actor_id), or_(
            assigned, Inspection.status == "submitted", company_booking_member(actor_id, holds("view")),
        ))
    row = (await db.execute(query)).one_or_none()
    if row is None:
        raise HTTPException(404, detail={"code": "INSPECTION_NOT_FOUND"})
    return InspectionAccess(RequestRecord(*row[:5]), row[5], row[6])
