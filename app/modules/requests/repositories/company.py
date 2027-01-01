from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.journey import BookingJourney
from app.modules.catalog.models.service_type import ServiceType
from app.modules.checkout.models.checkout import Checkout, CheckoutQuote
from app.modules.checkout.repositories.activity_vehicles import activity_vehicles
from app.modules.inspections.models.inspection import Inspection
from app.modules.inspections.models.rating import InspectionRating
from app.modules.markets.models.market import Market
from app.modules.pricing.models.rate import ProviderRate, Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.repositories.company_payments import request_income
from app.modules.requests.repositories.company_reviews import visible_comment
from app.modules.requests.repositories.inspection_request import RequestRecord
from app.modules.requests.schemas.inspection_request import CompanyRequestView
from app.modules.requests.services.inspection_request import request_view
from app.modules.users.models.user import User


async def company_request_views(db: AsyncSession, records: list[RequestRecord]) -> list[CompanyRequestView]:
    """What a shop manager needs to assign an appointment: the vehicle, the customer and the service."""
    if not records:
        return []
    rows = await db.execute(
        select(InspectionRequest.id, User.full_name, ServiceType.name.label("service"), Market.timezone,
               func.coalesce(Checkout.meeting_address, CheckoutQuote.details["meeting_address"].as_string()).label("address"),
               CheckoutQuote.details["vehicle_description"].as_string().label("vehicle"),
               CheckoutQuote.channel, BookingJourney.departed_at, BookingJourney.arrived_at, Inspection.id.label("inspection_id"),
               Inspection.status.label("inspection_status"), Inspection.started_at, InspectionRating)
        .join(Quote, Quote.id == InspectionRequest.quote_id).join(ProviderRate, ProviderRate.id == Quote.rate_id)
        .join(User, User.id == Quote.customer_id).join(ServiceType, ServiceType.id == ProviderRate.service_type_id)
        .join(Market, Market.id == Quote.market_id)
        .outerjoin(Checkout, Checkout.request_id == InspectionRequest.id)
        .outerjoin(CheckoutQuote, CheckoutQuote.id == Checkout.id)
        .outerjoin(Booking, Booking.request_id == InspectionRequest.id)
        .outerjoin(BookingJourney, BookingJourney.booking_id == Booking.id)
        .outerjoin(Inspection, Inspection.booking_id == Booking.id)
        .outerjoin(InspectionRating, InspectionRating.booking_id == Booking.id)
        .where(InspectionRequest.id.in_([record.request.id for record in records]))
    )
    details = {row.id: row for row in rows}
    vehicles = await activity_vehicles(db, [record.quote.id for record in records])
    income: dict[UUID, int] = {}
    for provider_id, currency in {(record.rate.provider_id, record.quote.currency) for record in records}:
        income |= await request_income(db, provider_id, currency, list(details))
    result = []
    for record in records:
        row, vehicle = details[record.request.id], vehicles.get(record.quote.id, {})
        result.append(CompanyRequestView(
            **request_view(record).model_dump(), customer_name=row.full_name, service_name=row.service,
            timezone=row.timezone, meeting_address=row.address,
            vehicle_description=vehicle.get("vehicle_description") or row.vehicle,
            vehicle_photo_url=vehicle.get("vehicle_photo_url"),
            can_reassign=(record.request.status == "confirmed" and record.quote.starts_at > now()
                          and not (row.departed_at or row.arrived_at or row.inspection_id)),
            finds_replacement=record.request.status == "confirmed" and row.channel == "automatic",
            inspection_status=row.inspection_status, departed_at=row.departed_at, arrived_at=row.arrived_at,
            inspection_started_at=row.started_at, income_minor=income.get(record.request.id),
            review={"stars": row.InspectionRating.stars, **visible_comment(row.InspectionRating)} if row.InspectionRating else None,
        ))
    return result
