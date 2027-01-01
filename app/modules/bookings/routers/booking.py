from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import AwareDatetime, BaseModel
from sqlalchemy import and_, exists, or_, select

from app.api.dependencies import Database
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.schemas.booking import AssignedBookingView, BookingDetailView, BookingView, CustomerBookingView
from app.modules.bookings.services.booking import booking_view, evaluator_booking_details
from app.modules.bookings.services.reschedule import move_booking, reschedule_slots
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.catalog.routers.service_type import PageLimit
from app.modules.checkout.repositories.activity_vehicles import activity_vehicles, appointment_vehicles
from app.modules.checkout.repositories.customer_confirmation import awaiting_customer_confirmation
from app.modules.inspections.models.inspection import Inspection
from app.modules.inspections.services.rating import booking_rating_statuses
from app.modules.pricing.models.rate import Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.repositories.inspection_request import (
    RequestRecord,
    assigned_evaluator_access,
    booking_access,
    request_page,
    request_records,
)
from app.modules.requests.schemas.inspection_request import CancelRequest
from app.modules.requests.services.inspection_request import (
    cancel_request,
    read_request,
)

router = APIRouter(tags=["bookings"], dependencies=[Depends(auth_ip_budget)])


def booking_not_found() -> HTTPException:
    return HTTPException(404, detail={"code": "BOOKING_NOT_FOUND"})


@router.get("/bookings", response_model=list[CustomerBookingView], response_model_exclude_unset=True)
async def customer_bookings(db: Database, identity: CurrentUser, before: UUID | None = None, limit: PageLimit = 30,
                            starts_at_desc: bool = False, updated_at_desc: bool = False):
    scope = and_(Booking.id.is_not(None), Quote.customer_id == identity.user.id,
                 ~awaiting_customer_confirmation(InspectionRequest.id))
    records = await request_page(db, scope, before, limit, booking_cursor=True, starts_at_desc=starts_at_desc,
                                 updated_at_desc=updated_at_desc)
    vehicles = await activity_vehicles(db, (record.quote.id for record in records))
    ratings = await booking_rating_statuses(db, [record.booking.id for record in records
                                                 if record.request.status == "confirmed" and record.block.evaluator_id != identity.user.id])
    result = []
    for record in records:
        item = {**booking_view(record).model_dump(), **vehicles.get(record.quote.id, {})}
        if record.updated_at is not None:
            item["updated_at"] = record.updated_at
        if record.booking.id in ratings:
            item["service_rating"] = {"stars": ratings[record.booking.id]}
        result.append(item)
    return result


@router.get("/me/assigned-bookings", response_model=list[AssignedBookingView], response_model_exclude_unset=True)
async def assigned_bookings(
    db: Database, identity: CurrentUser, before: UUID | None = None, limit: PageLimit = 30, history: bool = False,
):
    submitted = exists(select(Inspection.id).where(Inspection.booking_id == Booking.id, Inspection.status == "submitted"))
    statuses = or_(InspectionRequest.status == "cancelled", submitted) if history else InspectionRequest.status == "confirmed"
    scope = and_(
        CalendarBlock.evaluator_id == identity.user.id,
        statuses,
        ~awaiting_customer_confirmation(InspectionRequest.id),
        booking_access(identity.user.id, include_cancelled=history),
    )
    records = await request_page(db, scope, before, limit, booking_cursor=True)
    confirmed = [record for record in records if record.request.status == "confirmed"]
    details = await evaluator_booking_details(db, confirmed)
    vehicles = await activity_vehicles(db, [record.quote.id for record in confirmed])
    reports = dict((await db.execute(select(Inspection.booking_id, Inspection.status).where(
        Inspection.booking_id.in_([record.booking.id for record in records]),
    ))).tuples().all())
    return [{
        **booking_view(record).model_dump(), "inspection_status": reports.get(record.booking.id),
        "evaluator_details": details.get(record.booking.id),
        "vehicle_photo_url": vehicles.get(record.quote.id, {}).get("vehicle_photo_url"),
    } for record in records]


@router.get("/bookings/{booking_id}", response_model=BookingDetailView, response_model_exclude_unset=True)
async def read_booking(booking_id: UUID, db: Database, identity: CurrentUser, include_evaluator_details: bool = False):
    actor = identity.user.id
    statement = request_records().where(Booking.id == booking_id, booking_access(actor, include_cancelled=True))
    if include_evaluator_details:
        assigned = and_(assigned_evaluator_access(actor), ~awaiting_customer_confirmation(InspectionRequest.id))
        statement = statement.add_columns(assigned.label("assigned"))
    row = (await db.execute(statement)).one_or_none()
    if row is None:
        raise booking_not_found()
    record = RequestRecord(*row[:5])
    result = booking_view(record).model_dump()
    if record.quote.customer_id == actor:
        vehicles = await appointment_vehicles(db, [record.quote.id])
        result.update(vehicles.get(record.quote.id, {}))
    elif include_evaluator_details and row.assigned:
        result["evaluator_details"] = (await evaluator_booking_details(db, [record]))[booking_id]
        vehicles = await activity_vehicles(db, [record.quote.id])
        if photo := vehicles.get(record.quote.id, {}).get("vehicle_photo_url"):
            result["vehicle_photo_url"] = photo
    return result


@router.post("/bookings/{booking_id}/cancel", response_model=BookingView)
async def customer_cancel_booking(
    booking_id: UUID, db: Database, identity: CurrentUser, data: CancelRequest | None = None,
):
    user = await confirm_current_session(db, identity)
    owned = select(Booking.request_id).join(InspectionRequest, InspectionRequest.id == Booking.request_id).join(
        Quote, Quote.id == InspectionRequest.quote_id,
    ).where(Booking.id == booking_id, Quote.customer_id == user.id)
    request_id = await db.scalar(owned)
    if request_id is None:
        raise booking_not_found()
    record = await read_request(db, request_id, Quote.customer_id == user.id, lock=True)
    await cancel_request(db, record, user.id, "customer", data.reason if data else None)
    return booking_view(record)


class RescheduleBooking(BaseModel):
    starts_at: AwareDatetime
    expected_starts_at: AwareDatetime


@router.get("/bookings/{booking_id}/reschedule")
async def booking_reschedule_slots(booking_id: UUID, db: Database, identity: CurrentUser, day: date | None = None):
    return await reschedule_slots(db, booking_id, identity.user.id, day)


@router.post("/bookings/{booking_id}/reschedule", response_model=BookingView)
async def reschedule_booking(booking_id: UUID, data: RescheduleBooking, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    return await move_booking(db, booking_id, actor.id, data.starts_at, data.expected_starts_at)
