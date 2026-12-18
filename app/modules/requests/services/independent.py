from datetime import UTC, timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import digest, now
from app.modules.auth.repositories.authentication import audit, limit
from app.modules.bookings.models.booking import Booking
from app.modules.catalog.models.service_type import ServiceType, VehicleClass
from app.modules.dispatch.services.invitation import (
    close_dispatch,
    dispatch_input,
    refill_dispatch,
)
from app.modules.markets.models.market import Market
from app.modules.payments.services.payment import cancel_request_payment
from app.modules.pricing.services.quote import require_customer, validate_slot
from app.modules.requests.models.independent import IndependentRequest
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.schemas.independent import IndependentCreate, IndependentView
from app.modules.requests.schemas.inspection_request import CancellationView
from app.modules.requests.services.inspection_request import (
    cancel_inspection,
    read_request,
)


def independent_query(customer_id: UUID):
    return (
        select(InspectionRequest, IndependentRequest, Booking.id)
        .join(IndependentRequest, IndependentRequest.request_id == InspectionRequest.id)
        .outerjoin(Booking, Booking.request_id == InspectionRequest.id)
        .where(IndependentRequest.customer_id == customer_id)
    )


def independent_view(request: InspectionRequest, details: IndependentRequest, booking_id: UUID | None) -> IndependentView:
    status = request.status
    if status == "collecting" and details.closes_at <= now():
        status = "expired"
    cancellation = None
    if request.cancelled_at is not None:
        cancellation = CancellationView(at=request.cancelled_at.astimezone(UTC), by=request.cancelled_by_kind,
                                        reason=request.cancellation_reason)
    return IndependentView(
        id=request.id, market_id=details.market_id, service_type_id=details.service_type_id,
        vehicle_class_id=details.vehicle_class_id, modality=details.modality,
        destination=dispatch_input(details).destination, status=status, starts_at=details.starts_at.astimezone(UTC),
        closes_at=details.closes_at.astimezone(UTC), created_at=request.created_at.astimezone(UTC),
        booking_id=booking_id, cancellation=cancellation,
    )


async def owned_independent(db: AsyncSession, customer_id: UUID, request_id: UUID, *, lock: bool = False):
    query = independent_query(customer_id).where(InspectionRequest.id == request_id)
    if lock:
        key = await db.scalar(query.with_only_columns(InspectionRequest.id).with_for_update(of=InspectionRequest))
        if key is None:
            raise HTTPException(404, detail={"code": "INDEPENDENT_REQUEST_NOT_FOUND"})
    row = (await db.execute(query)).one_or_none()
    if row is None:
        raise HTTPException(404, detail={"code": "INDEPENDENT_REQUEST_NOT_FOUND"})
    return row


async def create_independent(
    db: AsyncSession, customer_id: UUID, key: str, data: IndependentCreate,
) -> tuple[IndependentView, bool]:
    await require_customer(db, customer_id)
    key_hash = digest(key)
    normalized = data.model_copy(update={"starts_at": data.starts_at.astimezone(UTC)})
    input_hash = digest(normalized.model_dump_json())
    existing = (await db.execute(independent_query(customer_id).where(
        IndependentRequest.key_hash == key_hash,
    ))).one_or_none()
    if existing is not None:
        if existing[1].input_hash != input_hash:
            raise HTTPException(409, detail={"code": "IDEMPOTENCY_KEY_CONFLICT"})
        return independent_view(*existing), False

    starts_at = validate_slot(data)
    market = await db.get(Market, data.market_id)
    service = await db.get(ServiceType, data.service_type_id)
    vehicle = await db.get(VehicleClass, data.vehicle_class_id)
    if not market or not market.active or not service or not service.active or not vehicle or not vehicle.active:
        raise HTTPException(404, detail={"code": "CATALOG_ENTRY_NOT_FOUND"})
    await limit(db, "independent_request_user", str(customer_id), get_settings().quote_user_limit, 900)
    timestamp = now()
    request = InspectionRequest(status="collecting", created_at=timestamp)
    db.add(request)
    await db.flush()
    details = IndependentRequest(
        request_id=request.id, customer_id=customer_id, market_id=market.id, service_type_id=service.id,
        vehicle_class_id=vehicle.id, modality=data.modality,
        latitude=data.destination.latitude if data.destination else None,
        longitude=data.destination.longitude if data.destination else None,
        starts_at=starts_at, closes_at=min(starts_at, timestamp + timedelta(minutes=get_settings().dispatch_window_minutes)),
        dispatch_at=timestamp, key_hash=key_hash, input_hash=input_hash,
    )
    db.add(details)
    await db.flush()
    await refill_dispatch(db, request, details)
    audit(db, "independent_requested", customer_id, request.id)
    return independent_view(request, details, None), True


async def page_independent(
    db: AsyncSession, customer_id: UUID, before: UUID | None, count: int,
) -> list[IndependentView]:
    query = independent_query(customer_id)
    if before is not None:
        cursor = query.with_only_columns(InspectionRequest.created_at, InspectionRequest.id).where(
            InspectionRequest.id == before,
        ).correlate(None)
        query = query.where(tuple_(InspectionRequest.created_at, InspectionRequest.id) < cursor.scalar_subquery())
    rows = await db.execute(query.order_by(InspectionRequest.created_at.desc(), InspectionRequest.id.desc()).limit(count))
    return [independent_view(*row) for row in rows]


async def cancel_independent(db: AsyncSession, customer_id: UUID, request_id: UUID, reason: str | None) -> IndependentView:
    request, details, booking_id = await owned_independent(db, customer_id, request_id, lock=True)
    if request.status == "collecting" and details.closes_at <= now():
        raise HTTPException(409, detail={"code": "CANCELLATION_WINDOW_CLOSED"})
    block = None
    if booking_id is not None:
        record = await read_request(db, request_id, InspectionRequest.company_id.is_(None))
        block = record.block
    await cancel_inspection(db, request, details.starts_at, customer_id, "customer", reason, block)
    await cancel_request_payment(db, request_id, "customer")
    await close_dispatch(db, request_id, status="closed")
    return independent_view(request, details, booking_id)
