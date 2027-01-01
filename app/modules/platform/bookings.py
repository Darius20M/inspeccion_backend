"""One admin view of a booking, shared by the search, the cancellation queue and support."""
from sqlalchemy import Integer, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.journey import BookingJourney
from app.modules.bookings.models.support_case import BookingSupportCase
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.catalog.models.service_type import ServiceType, VehicleClass
from app.modules.checkout.models.checkout import CheckoutOffer, CheckoutQuote
from app.modules.checkout.repositories.activity_vehicles import checkout_vehicle
from app.modules.companies.models.company import Company
from app.modules.inspections.models.inspection import Inspection
from app.modules.payments.models.payment import Payment
from app.modules.pricing.models.rate import ProviderRate, Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.users.models.user import User
from app.modules.vehicles.models.vehicle import VehicleModel
from app.modules.vehicles.services.catalog_photos import photo_url

Customer = aliased(User)
VEHICLE = CheckoutQuote.details["vehicle_description"].as_string()
# A support case belongs to the customer unless a company opened it.
CaseCompany = aliased(Company)
CASE_AUTHOR = func.coalesce(CaseCompany.brand_name, Customer.full_name)
FEE = func.coalesce(Payment.cancellation_details["fee_minor"].as_string().cast(Integer), 0)
RATES = {"assigned": "assigned_bps", "en_route": "en_route_bps", "arrived": "arrived_bps",
         "inspection_started": "started_bps", "late_reservation": "scheduled_bps"}

# The administrator still has to keep or waive this charge.
CHARGE_PENDING = and_(
    InspectionRequest.status == "cancelled", InspectionRequest.cancelled_by_kind == "customer",
    Payment.status == "captured", FEE > 0, InspectionRequest.cancellation_review.is_(None),
    CheckoutQuote.details["cancellation_waiver"].is_(None),
)
# A company or an evaluator cancelled an accepted job and nobody has reviewed it.
PROVIDER_PENDING = and_(
    InspectionRequest.status == "cancelled", InspectionRequest.cancelled_by_kind.in_(("evaluator", "company")),
    InspectionRequest.cancellation_review.is_(None), Booking.id.is_not(None),
)


def fold(column):
    return func.translate(func.lower(func.coalesce(column, "")), "áéíóúüñ", "aeiouun")


def matches(words: list[str], *columns):
    """Every word must appear in at least one column, ignoring case and accents."""
    return and_(*(or_(*(fold(column).contains(word, autoescape=True) for column in columns)) for word in words))


def joined(*entities):
    return (select(*entities).select_from(InspectionRequest)
            .join(Quote, Quote.id == InspectionRequest.quote_id)
            .join(Customer, Customer.id == Quote.customer_id)
            .join(ProviderRate, ProviderRate.id == Quote.rate_id)
            .join(ServiceType, ServiceType.id == ProviderRate.service_type_id)
            .join(VehicleClass, VehicleClass.id == ProviderRate.vehicle_class_id)
            .outerjoin(Booking, Booking.request_id == InspectionRequest.id)
            .outerjoin(CalendarBlock, CalendarBlock.id == Booking.calendar_block_id)
            .outerjoin(BookingJourney, BookingJourney.booking_id == Booking.id)
            .outerjoin(Inspection, Inspection.booking_id == Booking.id)
            .outerjoin(CheckoutOffer, CheckoutOffer.booking_quote_id == Quote.id)
            .outerjoin(CheckoutQuote, CheckoutQuote.id == CheckoutOffer.checkout_id)
            .outerjoin(Payment, Payment.checkout_id == CheckoutQuote.id)
            .outerjoin(VehicleModel, checkout_vehicle()))


def joined_cases(*entities):
    return (joined(BookingSupportCase, *entities)
            .join(BookingSupportCase, BookingSupportCase.booking_id == Booking.id)
            .outerjoin(CaseCompany, CaseCompany.id == BookingSupportCase.company_id))


def charge(payment: Payment, waiver: dict | None, review: dict | None) -> dict | None:
    details = payment.cancellation_details or {}
    fee = details.get("fee_minor", 0)
    if not fee:
        return None
    terms = details.get("terms") or {}
    return {
        "fee_minor": fee, "held_minor": details.get("held_minor") or payment.amount_minor, "stage": details.get("stage"),
        "rate_bps": terms.get(RATES.get(details.get("stage"), "")), "capped": fee == terms.get("cap_minor"),
        # Only simulated captures can be returned from here. Sandbox gateways need their own review.
        "waivable": payment.mode == "simulated",
        "decision": "waived" if waiver else "kept" if review else None,
        "waiver_reason": (waiver or {}).get("reason"),
    }


async def booking_rows(db: AsyncSession, *filters, order=None, offset: int = 0, limit: int = 20) -> list[dict]:
    query = joined(
        InspectionRequest, Quote, Customer.full_name, Customer.id, ServiceType.name, VehicleClass.code, Booking,
        CalendarBlock.evaluator_id, BookingJourney, CheckoutOffer.checkout_id, VEHICLE,
        CheckoutQuote.details["cancellation_waiver"], VehicleModel.photo_key, Payment, Inspection.status,
    ).where(*filters).order_by(*(order or (Quote.starts_at.desc(), InspectionRequest.id))).offset(offset).limit(limit)
    result = []
    for (request, quote, customer, customer_id, service, vehicle_class, booking, evaluator_id, journey, checkout_id,
         vehicle, waiver, photo, payment, progress) in await db.execute(query):
        cancelled = request.status == "cancelled"
        owned = payment is not None and cancelled and request.cancelled_by_kind == "customer"
        result.append({
            "request_id": request.id, "booking_id": booking.id if booking else None, "checkout_id": checkout_id,
            "customer_id": customer_id, "customer_name": customer, "service_name": service,
            "evaluator_id": evaluator_id, "evaluator_name": booking.evaluator_name if booking else None,
            "provider_name": request.provider_name, "vehicle": vehicle, "vehicle_class": vehicle_class,
            "vehicle_photo_url": photo_url(photo), "starts_at": quote.starts_at, "status": request.status, "inspection_status": progress,
            "currency": quote.currency, "total_minor": quote.total_minor,
            "assigned_at": booking.confirmed_at if booking else None,
            "departed_at": journey.departed_at if journey else None, "arrived_at": journey.arrived_at if journey else None,
            "cancelled_at": request.cancelled_at, "cancelled_by": request.cancelled_by_kind,
            "cancellation_reason": request.cancellation_reason,
            "review": request.cancellation_review if cancelled and not owned else None,
            "charge": charge(payment, waiver, request.cancellation_review) if owned else None,
        })
    return result


async def count_bookings(db: AsyncSession, *filters) -> int:
    return await db.scalar(joined(func.count()).where(*filters)) or 0
