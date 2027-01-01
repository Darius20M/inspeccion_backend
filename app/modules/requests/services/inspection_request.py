from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.auth.repositories.authentication import audit
from app.modules.bookings.models.booking import Booking
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.checkout.models.checkout import CheckoutOffer, CheckoutQuote
from app.modules.checkout.services.policy import current_policy
from app.modules.companies.services.alerts import alert_managers
from app.modules.eligibility.schemas.coverage import Coordinates
from app.modules.notifications.services.push import enqueue_push, journey_push
from app.modules.payments.services import payment as payments
from app.modules.inspections.models.inspection import Inspection
from app.modules.pricing.models.rate import ProviderRate, Quote
from app.modules.pricing.services.quote import quote_view, require_customer
from app.modules.providers.models.provider import Provider
from app.modules.providers.repositories.provider import published_providers
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.users.models.user import User
from app.modules.requests.repositories.inspection_request import (
    RequestRecord,
    request_records,
)
from app.modules.requests.schemas.inspection_request import (
    ActorKind,
    CancellationView,
    EvaluatorView,
    FulfillmentView,
    RequestView,
)


def request_not_found() -> HTTPException:
    return HTTPException(404, detail={"code": "INSPECTION_REQUEST_NOT_FOUND"})


def evaluator_view(booking: Booking, block: CalendarBlock) -> EvaluatorView:
    return EvaluatorView(id=block.evaluator_id, full_name=booking.evaluator_name)


def fulfillment_view(record: RequestRecord) -> FulfillmentView:
    request, quote = record.request, record.quote
    destination = None
    if quote.destination_latitude is not None:
        destination = Coordinates(latitude=quote.destination_latitude, longitude=quote.destination_longitude)
    cancellation = None
    if request.cancelled_at is not None:
        cancellation = CancellationView(at=request.cancelled_at.astimezone(UTC), by=request.cancelled_by_kind,
                                        reason=request.cancellation_reason)
    return FulfillmentView(
        company_id=request.company_id, provider_name=request.provider_name,
        quote=quote_view(quote, record.rate), destination=destination, cancellation=cancellation,
    )


def request_view(record: RequestRecord) -> RequestView:
    request, quote, booking, block = record.request, record.quote, record.booking, record.block
    status = request.status
    if status == "awaiting_assignment" and quote.starts_at <= now():
        status = "expired"
    return RequestView(
        **fulfillment_view(record).model_dump(), id=request.id, status=status,
        created_at=request.created_at.astimezone(UTC), assignment_deadline=quote.starts_at.astimezone(UTC),
        booking_id=booking.id if booking else None, evaluator=evaluator_view(booking, block) if booking else None,
    )


async def read_request(
    db: AsyncSession, request_id: UUID, scope, *, lock: bool = False, lock_customer: bool = False,
) -> RequestRecord:
    """Lock order is users, then inspection_requests. Customer routes already hold their own user when they
    get here; whoever acts for somebody else and will confirm the booking must ask for `lock_customer`."""
    statement = request_records().where(InspectionRequest.id == request_id, scope)
    if lock_customer:
        customer_id = await db.scalar(statement.with_only_columns(Quote.customer_id))
        if customer_id is None:
            raise request_not_found()
        await db.get(User, customer_id, with_for_update=True)
    if lock:
        # Read the joined booking in a fresh statement after obtaining the lock.
        # An assignment waiting on this same request may have just inserted it.
        locked_id = await db.scalar(statement.with_only_columns(InspectionRequest.id).with_for_update(
            of=InspectionRequest,
        ))
        if locked_id is None:
            raise request_not_found()
    row = (await db.execute(statement)).one_or_none()
    if row is None:
        raise request_not_found()
    return RequestRecord(*row)


async def create_request(db: AsyncSession, customer_id: UUID, quote_id: UUID) -> tuple[RequestView, bool]:
    await require_customer(db, customer_id)
    await db.get(User, customer_id, with_for_update=True)
    statement = select(Quote, ProviderRate).join(ProviderRate, ProviderRate.id == Quote.rate_id).where(
        Quote.id == quote_id, Quote.customer_id == customer_id,
    ).with_for_update(of=Quote)
    row = (await db.execute(statement)).one_or_none()
    if row is None:
        raise HTTPException(404, detail={"code": "QUOTE_NOT_FOUND"})
    quote, rate = row

    existing = (await db.execute(request_records().where(
        InspectionRequest.quote_id == quote_id, InspectionRequest.company_id.is_not(None),
    ))).one_or_none()
    if existing:
        return request_view(RequestRecord(*existing)), False

    active_booking = await db.scalar(select(Booking.id).join(
        InspectionRequest, InspectionRequest.id == Booking.request_id,
    ).join(Quote, Quote.id == InspectionRequest.quote_id).outerjoin(
        Inspection, Inspection.booking_id == Booking.id,
    ).where(Quote.customer_id == customer_id, InspectionRequest.status == "confirmed",
            (Inspection.id.is_(None)) | (Inspection.status != "submitted")).limit(1))
    if active_booking:
        raise HTTPException(409, detail={"code": "CUSTOMER_HAS_ACTIVE_BOOKING"})

    timestamp = now()
    if quote.expires_at <= timestamp or quote.starts_at <= timestamp:
        raise HTTPException(409, detail={"code": "QUOTE_EXPIRED"})
    provider = await db.scalar(published_providers().where(Provider.id == rate.provider_id))
    if provider is None:
        raise HTTPException(409, detail={"code": "PROVIDER_UNAVAILABLE"})
    if provider.company_id is None:
        raise HTTPException(409, detail={"code": "COMPANY_QUOTE_REQUIRED"})

    if await current_policy(db, quote.market_id, rate.service_type_id, rate.vehicle_class_id, rate.modality):
        raise HTTPException(409, detail={"code": "USE_MANAGED_CHECKOUT"})
    if await db.scalar(select(CheckoutOffer.id).where(CheckoutOffer.booking_quote_id == quote.id)):
        raise HTTPException(409, detail={"code": "USE_MANAGED_CHECKOUT"})

    request = InspectionRequest(quote_id=quote.id, company_id=provider.company_id,
                                provider_name=provider.display_name, status="awaiting_assignment", created_at=timestamp)
    db.add(request)
    await db.flush()
    audit(db, "inspection_requested", customer_id, request.id)
    return request_view(RequestRecord(request, quote, rate, None, None)), True


async def cancel_request(
    db: AsyncSession, record: RequestRecord, actor_id: UUID, kind: ActorKind, reason: str | None,
) -> RequestView:
    if kind == "company" and record.request.status == "confirmed":
        checkout = await payments.request_checkout(db, record.request.id, lock=True)
        if checkout is not None:
            quote = await db.get(CheckoutQuote, checkout.id)
            if quote.channel == "automatic":
                from app.modules.checkout.services.fulfillment import relinquish

                offer_id = await db.scalar(select(CheckoutOffer.id).where(
                    CheckoutOffer.checkout_id == checkout.id, CheckoutOffer.status == "accepted",
                ))
                await relinquish(db, actor_id, offer_id, reason)
                return request_view(record)

    await cancel_inspection(db, record.request, record.quote.starts_at, actor_id, kind, reason, record.block)
    await payments.cancel_request_payment(db, record.request.id, kind)
    return request_view(record)


async def cancel_inspection(
    db: AsyncSession, request: InspectionRequest, starts_at: datetime, actor_id: UUID | None,
    kind: ActorKind, reason: str | None, block: CalendarBlock | None = None, *, force: bool = False,
) -> None:
    if request.status == "cancelled":
        return
    timestamp = now()
    if not force and (timestamp >= starts_at or request.status == "expired"):
        raise HTTPException(409, detail={"code": "CANCELLATION_WINDOW_CLOSED"})
    if block and block.status != "confirmed":
        raise HTTPException(409, detail={"code": "BOOKING_NOT_CANCELLABLE"})

    request.status = "cancelled"
    request.cancelled_at = timestamp
    request.cancelled_by = actor_id
    request.cancelled_by_kind = kind
    request.cancellation_reason = reason
    if block:
        block.status = "cancelled"
        booking_id = await db.scalar(select(Booking.id).where(Booking.calendar_block_id == block.id))
        if booking_id is not None:
            customer_id = await db.scalar(select(Quote.customer_id).where(Quote.id == request.quote_id))
            if customer_id is not None:
                # A cancellation the customer must read goes first and keeps its card.
                await journey_push(db, customer_id, booking_id, "closed", delay=timedelta(seconds=5))
            if kind == "customer":
                await enqueue_push(db, {block.evaluator_id}, "evaluator_booking_cancelled", booking_id)
                await db.execute(text("SELECT pg_notify('evaluator_realtime', 'refresh')"))
            elif kind == "company" and customer_id is not None:
                await enqueue_push(db, {customer_id}, "company_cancelled_booking", booking_id)
    if kind == "customer":
        await alert_managers(db, request.company_id, "cancelled", "company_cancelled", request.id)
    audit(db, "inspection_cancelled", actor_id, request.id)
