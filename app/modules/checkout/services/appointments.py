from uuid import UUID

from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.bookings.models.booking import Booking
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.catalog.models.service_type import ServiceType
from app.modules.checkout.models.checkout import Checkout, CheckoutOffer, CheckoutPolicy, CheckoutQuote
from app.modules.checkout.schemas.checkout import ScheduledCheckoutOfferView, ScheduledCheckoutView
from app.modules.inspections.models.inspection import Inspection
from app.modules.markets.models.market import Market
from app.modules.pricing.models.rate import Quote
from app.modules.providers.models.provider import Provider
from app.modules.providers.repositories.provider import published_providers
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.repositories.inspection_request import assigned_evaluator_access


def appointments():
    return (select(Checkout, CheckoutQuote, Market, ServiceType.name, Booking, Inspection.status, Quote.center_snapshot)
            .join(CheckoutQuote, CheckoutQuote.id == Checkout.id)
            .join(CheckoutPolicy, CheckoutPolicy.id == CheckoutQuote.policy_id)
            .join(Market, Market.id == CheckoutPolicy.market_id)
            .join(ServiceType, ServiceType.id == CheckoutPolicy.service_type_id)
            .outerjoin(InspectionRequest, InspectionRequest.id == Checkout.request_id)
            .outerjoin(Quote, Quote.id == InspectionRequest.quote_id)
            .outerjoin(Booking, Booking.request_id == Checkout.request_id)
            .outerjoin(Inspection, Inspection.booking_id == Booking.id)
            .where(CheckoutQuote.timing == "scheduled"))


async def customer_appointments(db: AsyncSession, actor_id: UUID, before: UUID | None,
                                limit: int) -> list[ScheduledCheckoutView]:
    scope = CheckoutQuote.customer_id == actor_id
    query = appointments().outerjoin(CheckoutOffer, (CheckoutOffer.checkout_id == Checkout.id)
                                     & (CheckoutOffer.status == "accepted")).add_columns(CheckoutOffer).where(scope)
    if before:
        cursor = (select(Checkout.created_at, Checkout.id)
                  .join(CheckoutQuote, CheckoutQuote.id == Checkout.id)
                  .where(scope, Checkout.id == before, CheckoutQuote.timing == "scheduled"))
        query = query.where(tuple_(Checkout.created_at, Checkout.id) < cursor.scalar_subquery())
    rows = await db.execute(query.order_by(Checkout.created_at.desc(), Checkout.id.desc()).limit(limit))
    results = []
    for checkout, quote, market, service, booking, inspection_status, center, offer in rows:
        status = checkout.status
        if status in {"searching", "awaiting_assignment"}:
            status = "pending"
        elif status == "assigned" and inspection_status == "submitted":
            status = "completed"
        if center is None and quote.channel == "direct":
            center = next((option.get("center") for option in quote.details["location_options"] if option.get("center")), None)
        price = offer.details.get("price", quote.price) if offer else quote.price
        results.append(ScheduledCheckoutView(
            id=checkout.id, starts_at=quote.starts_at, timezone=market.timezone,
            vehicle_description=quote.details.get("vehicle_description"), service=service, market=market.name,
            modality=quote.details["modality"], status=status, amount_minor=price["total_minor"],
            price_is_maximum=offer is None and quote.details.get("price_is_maximum", False),
            currency=quote.price["currency"], booking_id=booking.id if status in {"assigned", "completed"} and booking else None,
            evaluator_name=booking.evaluator_name if status in {"assigned", "completed", "awaiting_customer"} and booking else None,
            center=center,
        ))
    return results


async def evaluator_appointments(db: AsyncSession, actor_id: UUID, assigned: bool, after: UUID | None,
                                 limit: int) -> list[ScheduledCheckoutOfferView]:
    query = appointments().add_columns(CheckoutOffer, Provider.evaluator_id).join(
        CheckoutOffer, CheckoutOffer.checkout_id == Checkout.id,
    ).join(Provider, Provider.id == CheckoutOffer.provider_id)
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
        can_withdraw=assigned and evaluator_id == actor_id,
    ) for checkout, quote, market, service, booking, _, _, offer, evaluator_id in rows]
