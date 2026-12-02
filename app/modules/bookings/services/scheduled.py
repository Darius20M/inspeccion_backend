from datetime import timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.auth.repositories.authentication import audit
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.scheduled import ScheduledRequest
from app.modules.bookings.schedule_rules import validate_scheduled_start
from app.modules.bookings.schemas.scheduled import ScheduledCreate, ScheduledSlot, ScheduledView
from app.modules.bookings.services.booking import confirm_booking
from app.modules.catalog.models.service_type import ServiceType, VehicleClass
from app.modules.eligibility.models.coverage import HomeCoverage
from app.modules.eligibility.schemas.coverage import Coordinates
from app.modules.inspections.models.inspection import Inspection
from app.modules.markets.models.market import Market
from app.modules.pricing.models.rate import ProviderRate
from app.modules.pricing.repositories.rate import available_rates, priced_providers
from app.modules.pricing.schemas.rate import ServiceSlot
from app.modules.pricing.services.quote import candidate, distance_for, require_customer, store_quote, validate_slot
from app.modules.providers.models.provider import Provider
from app.modules.providers.repositories.provider import published_providers
from app.modules.providers.services.provider import require_independent
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.repositories.inspection_request import RequestRecord
from app.modules.requests.services.inspection_request import cancel_inspection, read_request
from app.modules.users.models.user import User

EDIT_LEAD = timedelta(hours=1)


def unavailable() -> HTTPException:
    return HTTPException(409, detail={"code": "SCHEDULED_REQUEST_UNAVAILABLE"})


def slot_for(row: ScheduledRequest) -> ServiceSlot:
    return ServiceSlot(service_type_id=row.service_type_id, vehicle_class_id=row.vehicle_class_id, modality="home",
                       starts_at=row.starts_at, destination=Coordinates(latitude=row.latitude, longitude=row.longitude))


def view_query():
    return select(ScheduledRequest, Market, ServiceType.name, Booking.evaluator_name, InspectionRequest.status,
                  Inspection.status).join(Market, Market.id == ScheduledRequest.market_id).join(
        ServiceType, ServiceType.id == ScheduledRequest.service_type_id,
    ).outerjoin(Booking, Booking.id == ScheduledRequest.booking_id).outerjoin(
        InspectionRequest, InspectionRequest.id == Booking.request_id,
    ).outerjoin(Inspection, Inspection.booking_id == Booking.id)


def to_view(record, actor_id: UUID) -> ScheduledView:
    row, market, service, evaluator_name, booking_status, inspection_status = record
    participant = actor_id in {row.customer_id, row.evaluator_id}
    if row.cancelled_by or booking_status == "cancelled":
        status = "cancelled"
    elif inspection_status == "submitted":
        status = "completed"
    elif row.booking_id:
        status = "accepted"
    else:
        status = "published" if row.starts_at > now() else "expired"
    return ScheduledView(
        id=row.id, vehicle_description=row.vehicle_description, market=market.name, service=service,
        timezone=market.timezone, starts_at=row.starts_at, editable_until=row.starts_at - EDIT_LEAD,
        status=status, booking_id=row.booking_id if participant else None,
        evaluator_name=evaluator_name if participant else None,
        location=Coordinates(latitude=row.latitude, longitude=row.longitude) if participant else None,
    )


async def view(db: AsyncSession, request_id: UUID, actor_id: UUID) -> ScheduledView:
    result = await db.execute(view_query().where(ScheduledRequest.id == request_id))
    return to_view(result.one(), actor_id)


async def fetch_row(db: AsyncSession, request_id: UUID, *, lock: bool = False) -> ScheduledRequest:
    row = await db.get(ScheduledRequest, request_id, with_for_update=lock, populate_existing=lock)
    if row is None:
        raise HTTPException(404, detail={"code": "SCHEDULED_REQUEST_NOT_FOUND"})
    return row


async def page(db: AsyncSession, scope, actor_id: UUID, after: UUID | None, limit: int) -> list[ScheduledView]:
    query = view_query().where(scope)
    if after is not None:
        cursor = select(ScheduledRequest.starts_at, ScheduledRequest.id).where(
            ScheduledRequest.id == after, scope,
        ).correlate(None)
        query = query.where(tuple_(ScheduledRequest.starts_at, ScheduledRequest.id) > cursor.scalar_subquery())
    rows = await db.execute(query.order_by(ScheduledRequest.starts_at, ScheduledRequest.id).limit(limit))
    return [to_view(row, actor_id) for row in rows]


async def open_scope(db: AsyncSession, evaluator_id: UUID):
    await require_independent(db, evaluator_id)
    provider = await db.scalar(published_providers().where(Provider.evaluator_id == evaluator_id))
    if provider is None or not await db.get(HomeCoverage, provider.id):
        raise HTTPException(403, detail={"code": "EVALUATOR_PRESENCE_FORBIDDEN"})
    rates = available_rates().with_only_columns(ProviderRate.id).where(
        ProviderRate.provider_id == provider.id, ProviderRate.modality == "home",
        ProviderRate.service_type_id == ScheduledRequest.service_type_id,
        ProviderRate.vehicle_class_id == ScheduledRequest.vehicle_class_id,
    ).correlate(ScheduledRequest)
    return (
        (ScheduledRequest.market_id == provider.market_id) & (ScheduledRequest.customer_id != evaluator_id)
        & (ScheduledRequest.starts_at > now()) & ScheduledRequest.booking_id.is_(None)
        & ScheduledRequest.cancelled_by.is_(None) & rates.exists()
    )


async def publish(db: AsyncSession, actor_id: UUID, data: ScheduledCreate) -> ScheduledView:
    await require_customer(db, actor_id)
    await db.get(User, actor_id, with_for_update=True)
    existing = await db.get(ScheduledRequest, data.id)
    if existing:
        if existing.customer_id != actor_id:
            raise unavailable()
        if (existing.market_id, existing.service_type_id, existing.vehicle_class_id, existing.vehicle_description,
                existing.starts_at, existing.latitude, existing.longitude) != (
                data.market_id, data.service_type_id, data.vehicle_class_id, data.vehicle_description[:100],
                data.starts_at, data.location.latitude, data.location.longitude):
            raise HTTPException(409, detail={"code": "IDEMPOTENCY_KEY_CONFLICT"})
        return await view(db, data.id, actor_id)
    timestamp = now()
    validate_scheduled_start(data.starts_at, timestamp)
    market = await db.get(Market, data.market_id)
    service = await db.get(ServiceType, data.service_type_id)
    vehicle = await db.get(VehicleClass, data.vehicle_class_id)
    if not all(entry and entry.active for entry in (market, service, vehicle)):
        raise HTTPException(404, detail={"code": "CATALOG_ENTRY_NOT_FOUND"})
    row = ScheduledRequest(
        id=data.id, customer_id=actor_id, market_id=data.market_id, service_type_id=data.service_type_id,
        vehicle_class_id=data.vehicle_class_id, vehicle_description=data.vehicle_description[:100],
        starts_at=data.starts_at, latitude=data.location.latitude, longitude=data.location.longitude,
        created_at=timestamp, updated_at=timestamp,
    )
    validate_slot(slot_for(row))
    db.add(row)
    await db.flush()
    audit(db, "scheduled_request_published", actor_id, row.id)
    return await view(db, row.id, actor_id)


async def release_booking(db: AsyncSession, row: ScheduledRequest, actor_id: UUID, kind, reason: str | None) -> None:
    if row.booking_id is None:
        return
    booking = await db.get(Booking, row.booking_id)
    record = await read_request(db, booking.request_id, InspectionRequest.scheduled_publication.is_(True), lock=True)
    cancel_inspection(db, record.request, row.starts_at, actor_id, kind, reason, record.block)


async def edit(db: AsyncSession, request_id: UUID, actor_id: UUID, data: ScheduledSlot) -> ScheduledView:
    row = await fetch_row(db, request_id, lock=True)
    if row.customer_id != actor_id:
        raise HTTPException(404, detail={"code": "SCHEDULED_REQUEST_NOT_FOUND"})
    current = await view(db, row.id, actor_id)
    if current.status not in {"published", "accepted"}:
        raise unavailable()
    timestamp = now()
    if timestamp > row.starts_at - EDIT_LEAD:
        raise HTTPException(409, detail={"code": "SCHEDULE_EDIT_WINDOW_CLOSED"})
    if (row.starts_at, row.latitude, row.longitude) == (data.starts_at, data.location.latitude, data.location.longitude):
        return current
    if data.starts_at != row.starts_at:
        validate_scheduled_start(data.starts_at, timestamp)
    await release_booking(db, row, actor_id, "customer", "El cliente modificó la solicitud agendada.")
    row.booking_id = row.evaluator_id = None
    row.starts_at = data.starts_at
    row.latitude, row.longitude = data.location.latitude, data.location.longitude
    row.updated_at = timestamp
    validate_slot(slot_for(row))
    await db.flush()
    audit(db, "scheduled_request_updated", actor_id, row.id)
    return await view(db, row.id, actor_id)


async def cancel(db: AsyncSession, request_id: UUID, actor_id: UUID, as_customer: bool, reason: str | None) -> ScheduledView:
    row = await fetch_row(db, request_id, lock=True)
    owner = row.customer_id if as_customer else row.evaluator_id
    if owner != actor_id:
        raise HTTPException(404, detail={"code": "SCHEDULED_REQUEST_NOT_FOUND"})
    current = await view(db, row.id, actor_id)
    if current.status == "cancelled":
        return current
    if current.status not in {"published", "accepted"} or row.starts_at <= now():
        raise HTTPException(409, detail={"code": "CANCELLATION_WINDOW_CLOSED"})
    kind = "customer" if as_customer else "evaluator"
    await release_booking(db, row, actor_id, kind, reason)
    row.cancelled_by, row.updated_at = kind, now()
    await db.flush()
    audit(db, "scheduled_request_cancelled", actor_id, row.id)
    return await view(db, row.id, actor_id)


async def acceptance_basis(db: AsyncSession, row: ScheduledRequest, evaluator_id: UUID):
    await require_independent(db, evaluator_id)
    slot = slot_for(row)
    entry = (await db.execute(priced_providers(slot).where(
        Provider.evaluator_id == evaluator_id, Provider.market_id == row.market_id,
    ))).one_or_none()
    basis = await candidate(db, slot, entry, row.starts_at) if entry else None
    if not basis:
        raise HTTPException(409, detail={"code": "EVALUATOR_UNAVAILABLE"})
    return basis


async def accept(db: AsyncSession, request_id: UUID, evaluator_id: UUID) -> ScheduledView:
    await require_independent(db, evaluator_id)
    row = await fetch_row(db, request_id)
    if row.booking_id and row.evaluator_id == evaluator_id:
        return await view(db, row.id, evaluator_id)
    if row.booking_id or row.cancelled_by or row.customer_id == evaluator_id or row.starts_at <= now():
        raise unavailable()
    version = row.updated_at
    slot = slot_for(row)
    basis = await acceptance_basis(db, row, evaluator_id)
    await db.commit()
    meters = await distance_for(basis, slot)
    db.expire_all()
    row = await fetch_row(db, request_id, lock=True)
    if row.booking_id and row.evaluator_id == evaluator_id:
        return await view(db, row.id, evaluator_id)
    if row.booking_id or row.cancelled_by or row.updated_at != version or row.starts_at <= now():
        raise unavailable()
    if basis != await acceptance_basis(db, row, evaluator_id):
        raise unavailable()
    quote = await store_quote(db, row.customer_id, slot, basis, meters)
    request = InspectionRequest(status="collecting", created_at=now(), scheduled_publication=True)
    db.add(request)
    await db.flush()
    rate = await db.get(ProviderRate, quote.rate_id)
    booking, _ = await confirm_booking(db, RequestRecord(request, quote, rate, None, None), evaluator_id, evaluator_id)
    row.booking_id, row.evaluator_id, row.updated_at = booking.id, evaluator_id, now()
    await db.flush()
    return await view(db, row.id, evaluator_id)
