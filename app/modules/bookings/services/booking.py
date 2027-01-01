from datetime import UTC
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.auth.repositories.authentication import audit
from app.modules.availability.models.availability import Availability
from app.modules.availability.services.availability import (
    fits_weekly_hours,
    free_evaluator_schedules,
    free_independent_evaluator,
)
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.journey import BookingJourney
from app.modules.bookings.schemas.booking import AssignedCustomerContact, BookingView, EvaluatorBookingDetails
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.calendar.repositories.calendar_block import (
    center_has_capacity,
    release_expired,
)
from app.modules.catalog.models.service_type import ServiceType, VehicleClass
from app.modules.centers.models.center import Center, CenterService
from app.modules.checkout.models.checkout import Checkout, CheckoutQuote
from app.modules.eligibility.models.coverage import HomeCoverage
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.inspections.models.inspection import Inspection
from app.modules.markets.models.market import Market
from app.modules.memberships.models.membership import CompanyMembership
from app.modules.notifications.services.push import customer_booking_push, enqueue_push
from app.modules.payments.services import payment as payments
from app.modules.pricing.models.rate import ProviderRate, Quote
from app.modules.providers.models.provider import Provider
from app.modules.providers.repositories.provider import published_providers
from app.modules.requests.repositories.inspection_request import RequestRecord
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.schemas.inspection_request import EvaluatorView
from app.modules.requests.services.inspection_request import (
    evaluator_view,
    fulfillment_view,
)
from app.modules.users.models.user import CustomerProfile, User


def booking_view(record: RequestRecord) -> BookingView:
    booking, block = record.booking, record.block
    return BookingView(
        **fulfillment_view(record).model_dump(), id=booking.id, request_id=record.request.id,
        status=record.request.status, confirmed_at=booking.confirmed_at.astimezone(UTC),
        evaluator=evaluator_view(booking, block),
        scheduled_publication=record.request.scheduled_publication,
    )


async def evaluator_booking_details(db: AsyncSession, records: list[RequestRecord]) -> dict[UUID, EvaluatorBookingDetails]:
    if not records:
        return {}
    statement = (
        select(
            Booking.id, InspectionRequest.created_at,
            User.full_name, User.email, CustomerProfile.phone, CustomerProfile.city,
            func.coalesce(Checkout.meeting_address, CheckoutQuote.details["meeting_address"].as_string()).label("meeting_address"),
            CheckoutQuote.details["vehicle_description"].as_string().label("vehicle_description"),
            VehicleClass.name.label("vehicle_class"), ServiceType.name.label("service_name"), Market.timezone,
            BookingJourney.departed_at, BookingJourney.arrived_at,
        )
        .select_from(Booking)
        .join(InspectionRequest, InspectionRequest.id == Booking.request_id)
        .join(Quote, Quote.id == InspectionRequest.quote_id)
        .join(ProviderRate, ProviderRate.id == Quote.rate_id)
        .join(User, User.id == Quote.customer_id)
        .outerjoin(CustomerProfile, CustomerProfile.user_id == User.id)
        .outerjoin(Checkout, Checkout.request_id == InspectionRequest.id)
        .outerjoin(CheckoutQuote, CheckoutQuote.id == Checkout.id)
        .outerjoin(BookingJourney, BookingJourney.booking_id == Booking.id)
        .join(VehicleClass, VehicleClass.id == ProviderRate.vehicle_class_id)
        .join(ServiceType, ServiceType.id == ProviderRate.service_type_id)
        .join(Market, Market.id == Quote.market_id)
        .where(Booking.id.in_([record.booking.id for record in records]))
    )
    return {row.id: EvaluatorBookingDetails(
        customer=AssignedCustomerContact(full_name=row.full_name, email=row.email, phone=row.phone, city=row.city),
        meeting_address=row.meeting_address, vehicle_description=row.vehicle_description,
        vehicle_class=row.vehicle_class, service_name=row.service_name, timezone=row.timezone,
        requested_at=row.created_at, departed_at=row.departed_at, arrived_at=row.arrived_at,
    ) for row in await db.execute(statement)}


def validate_pending(record: RequestRecord) -> None:
    if record.request.status not in {"awaiting_assignment", "collecting"}:
        raise HTTPException(409, detail={"code": "REQUEST_NOT_ASSIGNABLE"})
    if record.quote.starts_at <= now():
        raise HTTPException(409, detail={"code": "REQUEST_EXPIRED"})


async def current_provider(db: AsyncSession, record: RequestRecord) -> tuple[Provider, Market]:
    quote, rate = record.quote, record.rate
    provider = await db.scalar(published_providers().where(
        Provider.id == rate.provider_id, Provider.company_id == record.request.company_id,
    ))
    service = await db.get(ServiceType, rate.service_type_id)
    vehicle_class = await db.get(VehicleClass, rate.vehicle_class_id)
    if provider is None or not service.active or not vehicle_class.active:
        raise HTTPException(409, detail={"code": "OFFER_UNAVAILABLE"})
    return provider, await db.get(Market, quote.market_id)


async def eligible_evaluators(
    db: AsyncSession, record: RequestRecord, provider: Provider, market: Market,
    evaluator_id: UUID | None = None, *, capabilities: list[str] | None = None,
) -> list[EvaluatorView]:
    quote = record.quote
    if capabilities is None and record.request.id is not None:
        capabilities = await payments.request_technician_requirements(db, record.request.id)
    if quote.center_id is None and provider.evaluator_id is not None and provider.accept_any_request:
        if evaluator_id is not None and provider.evaluator_id != evaluator_id:
            return []
        rows = await db.execute(free_independent_evaluator(provider, quote.starts_at, quote.ends_at, capabilities=capabilities))
        return [EvaluatorView(id=user_id, full_name=name) for user_id, name in rows]
    query = free_evaluator_schedules(provider, quote.starts_at, quote.ends_at, capabilities=capabilities).add_columns(
        Availability.evaluator_id, User.full_name,
    )
    if evaluator_id is not None:
        query = query.where(Availability.evaluator_id == evaluator_id)
    rows = await db.execute(query.order_by(User.full_name, Availability.evaluator_id))
    return [EvaluatorView(id=user_id, full_name=name) for hours, user_id, name in rows
            if fits_weekly_hours(hours, quote.starts_at, quote.ends_at, market.timezone)]


async def validate_reassignable(db: AsyncSession, record: RequestRecord) -> None:
    if record.quote.starts_at <= now():
        raise HTTPException(409, detail={"code": "REQUEST_EXPIRED"})
    journey = await db.get(BookingJourney, record.booking.id)
    started = await db.scalar(select(Inspection.id).where(Inspection.booking_id == record.booking.id))
    if record.block.status != "confirmed" or started or (journey and (journey.departed_at or journey.arrived_at)):
        raise HTTPException(409, detail={"code": "REQUEST_NOT_ASSIGNABLE"})


async def list_eligible_evaluators(db: AsyncSession, record: RequestRecord) -> list[EvaluatorView]:
    if record.request.status == "confirmed":
        # The current technician is excluded by their own calendar block.
        await validate_reassignable(db, record)
        return await eligible_evaluators(db, record, *await current_provider(db, record))
    validate_pending(record)
    provider, market = await current_provider(db, record)
    await validate_location(db, record, provider, market)
    return await eligible_evaluators(db, record, provider, market)


async def validate_location(
    db: AsyncSession, record: RequestRecord, provider: Provider, market: Market, *, lock: bool = False,
) -> None:
    quote = record.quote
    if quote.center_id is None:
        if provider.evaluator_id is not None and provider.accept_any_request:
            return
        coverage = await db.get(HomeCoverage, provider.id)
        if not coverage or quote.distance_meters > coverage.max_drive_meters:
            raise HTTPException(409, detail={"code": "HOME_COVERAGE_UNAVAILABLE"})
        return

    query = select(Center).join(CenterService, CenterService.center_id == Center.id).where(
        Center.id == quote.center_id, Center.provider_id == provider.id, Center.active.is_(True),
        CenterService.service_type_id == record.rate.service_type_id,
    )
    if lock:
        query = query.with_for_update(of=Center)
    center = await db.scalar(query)
    if center is None or not fits_weekly_hours(center.hours, quote.starts_at, quote.ends_at, market.timezone):
        raise HTTPException(409, detail={"code": "CENTER_UNAVAILABLE"})
    if any(getattr(center, field) != quote.center_snapshot[field] for field in ("address", "latitude", "longitude")):
        raise HTTPException(409, detail={"code": "CENTER_LOCATION_CHANGED"})
    if not await center_has_capacity(db, center.id, center.capacity, quote.starts_at, quote.ends_at):
        raise HTTPException(409, detail={"code": "CENTER_AT_CAPACITY"})


async def reassign_booking(db: AsyncSession, record: RequestRecord, evaluator_id: UUID, actor_id: UUID) -> BookingView:
    """Hands a confirmed company appointment to another technician of the same team."""
    if record.block.evaluator_id == evaluator_id:
        return booking_view(record)
    await validate_reassignable(db, record)
    provider, market = await current_provider(db, record)
    member = await db.get(CompanyMembership, (record.request.company_id, evaluator_id))
    profile = await db.get(EvaluatorProfile, evaluator_id, with_for_update=True)
    available = await eligible_evaluators(db, record, provider, market, evaluator_id)
    if (not member or not member.active or member.role != "EVALUATOR" or not profile or profile.status != "approved"
            or not available):
        raise HTTPException(409, detail={"code": "EVALUATOR_UNAVAILABLE"})
    await release_expired(db, evaluator_id)
    previous = record.block.evaluator_id
    record.block.evaluator_id = evaluator_id
    record.booking.evaluator_name = available[0].full_name
    try:
        await db.flush()
    except IntegrityError as error:
        if getattr(error.orig, "sqlstate", None) == "23P01":
            raise HTTPException(409, detail={"code": "EVALUATOR_UNAVAILABLE"}) from None
        raise
    booking_id = record.booking.id
    audit(db, "booking_reassigned", actor_id, booking_id)
    await enqueue_push(db, {evaluator_id}, "assigned", booking_id, event_id=uuid4())
    await enqueue_push(db, {previous}, "booking_reassigned", booking_id, event_id=uuid4())
    await enqueue_push(db, {record.quote.customer_id}, "evaluator_changed", booking_id, event_id=uuid4())
    await db.execute(text("SELECT pg_notify('evaluator_realtime', 'refresh')"))
    return booking_view(record)


async def confirm_booking(
    db: AsyncSession, record: RequestRecord, evaluator_id: UUID, actor_id: UUID,
    *, provider_name: str | None = None, allow_outside_schedule: bool = False,
) -> tuple[BookingView, bool]:
    request, quote = record.request, record.quote
    if request.status == "confirmed" and record.block.evaluator_id == evaluator_id:
        return booking_view(record), False
    validate_pending(record)
    # Callers that locked an existing request already hold this user: users always go before inspection_requests.
    await db.get(User, quote.customer_id, with_for_update=True)
    overlaps = and_(Quote.starts_at < quote.ends_at, Quote.ends_at > quote.starts_at)
    conflicts = overlaps if request.scheduled_publication else or_(
        InspectionRequest.scheduled_publication.is_(False), Quote.starts_at <= now(), overlaps,
    )
    active_customer_booking = await db.scalar(select(Booking.id).join(
        InspectionRequest, InspectionRequest.id == Booking.request_id,
    ).join(Quote, Quote.id == InspectionRequest.quote_id).outerjoin(
        Inspection, Inspection.booking_id == Booking.id,
    ).where(Quote.customer_id == quote.customer_id, InspectionRequest.status == "confirmed",
            Booking.request_id != request.id, conflicts,
            (Inspection.id.is_(None)) | (Inspection.status != "submitted")).limit(1))
    if active_customer_booking:
        raise HTTPException(409, detail={"code": "CUSTOMER_HAS_ACTIVE_BOOKING"})
    await payments.require_request_authorization(db, request.id)
    provider, market = await current_provider(db, record)
    await validate_location(db, record, provider, market, lock=True)

    # Lock the professional before re-reading their work schedule. Calendar
    # writers take the same lock, and PostgreSQL enforces the global overlap rule.
    if request.company_id is not None:
        member = await db.get(CompanyMembership, (request.company_id, evaluator_id))
        if not member or not member.active or member.role != "EVALUATOR":
            raise HTTPException(409, detail={"code": "EVALUATOR_UNAVAILABLE"})
    elif provider.evaluator_id != evaluator_id:
        raise HTTPException(409, detail={"code": "EVALUATOR_UNAVAILABLE"})
    profile = await db.get(EvaluatorProfile, evaluator_id, with_for_update=True)
    if not profile or profile.status != "approved":
        raise HTTPException(409, detail={"code": "EVALUATOR_UNAVAILABLE"})
    active_booking = await db.scalar(select(Booking.id).join(
        CalendarBlock, CalendarBlock.id == Booking.calendar_block_id,
    ).join(InspectionRequest, InspectionRequest.id == Booking.request_id).join(
        Quote, Quote.id == InspectionRequest.quote_id,
    ).outerjoin(
        Inspection, Inspection.booking_id == Booking.id,
    ).where(CalendarBlock.evaluator_id == evaluator_id, CalendarBlock.status == "confirmed",
            InspectionRequest.status == "confirmed", Booking.request_id != request.id, conflicts,
            (Inspection.id.is_(None)) | (Inspection.status != "submitted")).limit(1))
    if active_booking:
        raise HTTPException(409, detail={"code": "EVALUATOR_HAS_ACTIVE_BOOKING"})
    available = await eligible_evaluators(db, record, provider, market, evaluator_id)
    if not available and (not allow_outside_schedule or provider.accept_any_request):
        raise HTTPException(409, detail={"code": "EVALUATOR_UNAVAILABLE"})
    evaluator = await db.get(User, evaluator_id)
    if not evaluator or not evaluator.active or evaluator.email_verified_at is None:
        raise HTTPException(409, detail={"code": "EVALUATOR_UNAVAILABLE"})
    validate_pending(record)
    await release_expired(db, evaluator_id)
    block = CalendarBlock(evaluator_id=evaluator_id, center_id=quote.center_id, source="booking",
                          starts_at=quote.starts_at, ends_at=quote.ends_at, status="confirmed")
    db.add(block)
    try:
        await db.flush()
    except IntegrityError as error:
        if getattr(error.orig, "sqlstate", None) == "23P01":
            raise HTTPException(409, detail={"code": "EVALUATOR_UNAVAILABLE"}) from None
        raise

    booking = Booking(request_id=request.id, calendar_block_id=block.id,
                      evaluator_name=available[0].full_name if available else evaluator.full_name,
                      confirmed_at=now())
    db.add(booking)
    if request.company_id is None:
        request.quote_id = quote.id
        request.provider_name = provider_name or provider.display_name
    request.status = "confirmed"
    await db.flush()
    checkout = await payments.mark_assigned(db, request.id, provider.id, quote.total_minor, quote.currency)
    await customer_booking_push(db, quote.customer_id, booking.id, checkout.id if checkout else None)
    await enqueue_push(db, {block.evaluator_id}, "assigned", booking.id)
    audit(db, "booking_confirmed", actor_id, booking.id)
    return booking_view(RequestRecord(request, quote, record.rate, booking, block)), True
