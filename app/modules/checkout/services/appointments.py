from datetime import UTC
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.bookings.journey_status import journey_status
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.journey import BookingJourney
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.catalog.models.service_type import ServiceType, VehicleClass
from app.modules.checkout.models.checkout import Checkout, CheckoutOffer, CheckoutPolicy, CheckoutQuote
from app.modules.checkout.repositories.activity_vehicles import checkout_vehicle
from app.modules.checkout.services import scheduled_payment
from app.modules.checkout.schemas.checkout import (
    ActivityCheckoutDetailView, ActivityCheckoutView, ActivityPaymentView, ScheduledCheckoutOfferView, Timing,
)
from app.modules.inspections.models.inspection import Inspection
from app.modules.ledger.models.entry import PaymentEntry
from app.modules.markets.models.market import Market
from app.modules.payments.models.payment import Payment
from app.modules.payments.services import routing
from app.modules.payments.services.customer_payment import pending_payment_operation
from app.modules.pricing.models.rate import Quote
from app.modules.providers.models.provider import Provider
from app.modules.providers.repositories.provider import published_providers
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.repositories.inspection_request import assigned_evaluator_access, reservation_activity_at
from app.modules.requests.schemas.inspection_request import CancellationView
from app.modules.rewards.services.pricing import final_price
from app.modules.users.models.user import User
from app.modules.vehicles.models.vehicle import VehicleModel
from app.modules.vehicles.services.catalog_photos import photo_url


def appointments(timing: Timing | None = "scheduled"):
    query = (select(Checkout, CheckoutQuote, Market, ServiceType.name, Booking, Inspection.status, Quote.center_snapshot)
            .join(CheckoutQuote, CheckoutQuote.id == Checkout.id)
            .join(CheckoutPolicy, CheckoutPolicy.id == CheckoutQuote.policy_id)
            .join(Market, Market.id == CheckoutPolicy.market_id)
            .join(ServiceType, ServiceType.id == CheckoutPolicy.service_type_id)
            .outerjoin(InspectionRequest, InspectionRequest.id == Checkout.request_id)
            .outerjoin(Quote, Quote.id == InspectionRequest.quote_id)
            .outerjoin(Booking, Booking.request_id == Checkout.request_id)
            .outerjoin(Inspection, Inspection.booking_id == Booking.id))
    return query.where(CheckoutQuote.timing == timing) if timing else query


async def customer_appointments(db: AsyncSession, actor_id: UUID, before: UUID | None,
                                limit: int, *, timing: Timing | None = "scheduled",
                                updated_at_desc: bool = False) -> list[ActivityCheckoutView]:
    scope = CheckoutQuote.customer_id == actor_id
    date = CheckoutQuote.starts_at if timing is None else Checkout.created_at
    if updated_at_desc:
        date = checkout_activity_at()
    query = customer_appointment_rows(timing).where(scope)
    if before:
        cursor = query.with_only_columns(date, Checkout.id).where(Checkout.id == before).correlate(None)
        query = query.where(tuple_(date, Checkout.id) < cursor.scalar_subquery())
    rows = await db.execute(query.order_by(date.desc(), Checkout.id.desc()).limit(limit))
    return [customer_appointment_view(*row, history=timing is None) for row in rows]


def checkout_activity_at():
    paid_at = select(func.max(PaymentEntry.created_at)).where(
        PaymentEntry.checkout_id == Checkout.id,
        PaymentEntry.kind.in_(("authorization", "capture", "release", "cancellation_fee", "refund")),
    ).correlate(Checkout).scalar_subquery()
    return func.greatest(Checkout.created_at, reservation_activity_at(), paid_at)


def customer_appointment_rows(timing: Timing | None):
    payment_at = select(func.max(PaymentEntry.created_at)).where(
        PaymentEntry.checkout_id == Payment.checkout_id,
        or_((Payment.status == "authorized") & (PaymentEntry.kind == "authorization"),
            (Payment.status == "captured") & PaymentEntry.kind.in_(("capture", "cancellation_fee")),
            (Payment.status == "released") & (PaymentEntry.kind == "release"),
            (Payment.status == "refunded") & (PaymentEntry.kind == "refund")),
    ).correlate(Payment).scalar_subquery()
    return appointments(timing).outerjoin(
        CheckoutOffer, (CheckoutOffer.checkout_id == Checkout.id) & (CheckoutOffer.status == "accepted"),
    ).outerjoin(VehicleModel, checkout_vehicle()).join(
        VehicleClass, VehicleClass.id == CheckoutPolicy.vehicle_class_id,
    ).outerjoin(Payment, Payment.checkout_id == Checkout.id).outerjoin(
        BookingJourney, BookingJourney.booking_id == Booking.id,
    ).add_columns(
        CheckoutOffer, VehicleModel.photo_key, InspectionRequest.status, VehicleClass.code, Payment,
        checkout_activity_at().label("updated_at"), BookingJourney.departed_at, BookingJourney.arrived_at,
        Inspection.started_at, payment_at.label("payment_at"), pending_payment_operation(),
    )


def customer_appointment_view(checkout, quote, market, service, booking, inspection_status, center, offer, photo_key,
                              request_status, vehicle_category, payment, updated_at, departed_at, arrived_at, started_at,
                              payment_at, pending_operation, *, history: bool) -> ActivityCheckoutView:
    status = checkout.status
    waiting_payment = status == scheduled_payment.STATUS
    if waiting_payment or status == "awaiting_assignment" or (status == "searching" and quote.timing == "scheduled"):
        status = "pending"
    elif status == "assigned":
        if request_status == "cancelled":
            status = "cancelled"
        elif inspection_status == "submitted":
            status = "completed"
    if center is None and quote.channel == "direct":
        center = next((option.get("center") for option in quote.details["location_options"] if option.get("center")), None)
    price = final_price(quote, offer)
    booking_visible = status in {"assigned", "completed"} or (history and status == "cancelled")
    evaluator_visible = booking_visible or status == "awaiting_customer"
    stage = journey_status(inspection_status=inspection_status, departed=departed_at is not None,
                           arrived=arrived_at is not None) if status == "assigned" and booking else None
    stage_at = {"assigned": booking.confirmed_at, "en_route": departed_at, "arrived": arrived_at,
                "in_progress": started_at}.get(stage) if stage else None
    return ActivityCheckoutView(
        id=checkout.id, starts_at=quote.starts_at, timezone=market.timezone, timing=quote.timing,
        request_id=checkout.request_id,
        vehicle_description=quote.details.get("vehicle_description"), vehicle_photo_url=photo_url(photo_key),
        vehicle_category=vehicle_category,
        service=service, market=market.name,
        modality=quote.details["modality"], status=status, amount_minor=price["total_minor"],
        price_is_maximum=offer is None and quote.details.get("price_is_maximum", False),
        currency=quote.price["currency"], booking_id=booking.id if booking and booking_visible else None,
        inspection_in_progress=status == "assigned" and inspection_status is not None,
        journey_status=stage, journey_status_at=stage_at,
        evaluator_name=booking.evaluator_name if booking and evaluator_visible else None,
        center=center,
        payment_opens_at=scheduled_payment.opens_at(quote) if waiting_payment else None,
        payment_deadline=checkout.deadline if waiting_payment else None,
        updated_at=updated_at,
        payment_summary=ActivityPaymentView(mode=payment.mode, status=payment.status, amount_minor=payment.amount_minor,
                                            captured_minor=payment.captured_minor, currency=payment.currency,
                                            occurred_at=payment_at, pending_operation=pending_operation) if payment else None,
    )


async def customer_appointment_detail(db: AsyncSession, actor_id: UUID, checkout_id: UUID) -> ActivityCheckoutDetailView:
    query = customer_appointment_rows(None).add_columns(InspectionRequest, Inspection.id).where(
        CheckoutQuote.customer_id == actor_id, Checkout.id == checkout_id,
    )
    row = (await db.execute(query)).one_or_none()
    if row is None:
        raise HTTPException(404, detail={"code": "CHECKOUT_NOT_FOUND"})
    summary = customer_appointment_view(*row[:-2], history=True)
    request, inspection_id = row[-2:]
    cancellation = None
    if request and request.cancelled_at:
        cancellation = CancellationView(at=request.cancelled_at.astimezone(UTC), by=request.cancelled_by_kind,
                                        reason=request.cancellation_reason)
    checkout, quote = row[:2]
    if checkout.status == scheduled_payment.STATUS and scheduled_payment.window_open(quote):
        summary.payment_options = routing.hosted_methods(quote, await routing.read_routing(db))
    direct_provider = next(iter(quote.details.get("location_options", [])), {}) if quote.channel == "direct" else {}
    return ActivityCheckoutDetailView(
        **summary.model_dump(), location=quote.details.get("location"),
        meeting_address=checkout.meeting_address or quote.details.get("meeting_address"),
        provider_name=request.provider_name if request and request.provider_name else direct_provider.get("provider_name"),
        cancellation=cancellation,
        inspection_id=inspection_id if summary.status == "completed" else None,
    )


async def evaluator_appointments(db: AsyncSession, actor_id: UUID, assigned: bool, after: UUID | None,
                                 limit: int) -> list[ScheduledCheckoutOfferView]:
    query = appointments().add_columns(CheckoutOffer, Provider.evaluator_id, User.full_name).join(
        CheckoutOffer, CheckoutOffer.checkout_id == Checkout.id,
    ).join(Provider, Provider.id == CheckoutOffer.provider_id).join(User, User.id == CheckoutQuote.customer_id)
    if assigned:
        query = query.join(CalendarBlock, CalendarBlock.id == Booking.calendar_block_id).where(
            CheckoutOffer.status == "accepted", Checkout.status.in_(("assigned", "awaiting_customer")),
            assigned_evaluator_access(actor_id),
            InspectionRequest.scheduled_publication.is_(True),
            (Inspection.id.is_(None)) | (Inspection.status != "submitted"),
        )
    else:
        query = query.where(
            Checkout.status == "searching", CheckoutOffer.status == "offered",
            CheckoutOffer.expires_at > now(), Checkout.deadline > now(), Provider.evaluator_id == actor_id,
            Provider.id.in_(published_providers().with_only_columns(Provider.id)),
        )
    if after:
        cursor = query.with_only_columns(CheckoutQuote.starts_at, CheckoutOffer.id).where(
            CheckoutOffer.id == after,
        ).correlate(None)
        query = query.where(tuple_(CheckoutQuote.starts_at, CheckoutOffer.id) > cursor.scalar_subquery())
    rows = await db.execute(query.order_by(CheckoutQuote.starts_at, CheckoutOffer.id).limit(limit))
    return [ScheduledCheckoutOfferView(
        id=offer.id, starts_at=quote.starts_at, timezone=market.timezone,
        vehicle_description=quote.details.get("vehicle_description"), service=service, market=market.name,
        status=("awaiting_customer" if checkout.status == "awaiting_customer" else "accepted")
        if assigned else "published", amount_minor=offer.details.get("price", quote.price)["provider_net_minor"],
        currency=quote.price["currency"], booking_id=booking.id if assigned else None,
        can_withdraw=assigned and evaluator_id == actor_id, modality=quote.details.get("modality"),
        place_name=(center or {}).get("name"), customer_name=customer_name if assigned else None,
    ) for checkout, quote, market, service, booking, _, center, offer, evaluator_id, customer_name in rows]
