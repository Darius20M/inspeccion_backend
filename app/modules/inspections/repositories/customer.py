from uuid import UUID

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.modules.bookings.journey_status import journey_status
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.journey import BookingJourney
from app.modules.catalog.models.service_type import VehicleClass
from app.modules.checkout.models.checkout import Checkout, CheckoutQuote
from app.modules.checkout.repositories.activity_vehicles import checkout_vehicle
from app.modules.checkout.repositories.customer_confirmation import awaiting_customer_confirmation
from app.modules.inspections.models.inspection import Inspection, InspectionTemplate
from app.modules.pricing.models.rate import ProviderRate, Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.vehicles.models.vehicle import VehicleModel
from app.modules.vehicles.services.catalog_photos import photo_url


def customer_reservation_status(user_id: UUID):
    return (
        select(Booking.request_id, VehicleClass.name.label("vehicle_class"))
        .select_from(Booking)
        .join(InspectionRequest, InspectionRequest.id == Booking.request_id)
        .join(Quote, Quote.id == InspectionRequest.quote_id)
        .join(ProviderRate, ProviderRate.id == Quote.rate_id)
        .join(VehicleClass, VehicleClass.id == ProviderRate.vehicle_class_id)
        .outerjoin(Inspection, Inspection.booking_id == Booking.id)
        .where(Quote.customer_id == user_id, InspectionRequest.status == "confirmed",
               ~awaiting_customer_confirmation(InspectionRequest.id))
    )


async def active_reservations(db: AsyncSession, user_id: UUID):
    in_progress = Inspection.status == "draft"
    travelling = or_(BookingJourney.departed_at.is_not(None), BookingJourney.arrived_at.is_not(None))
    upcoming_or_travelling = or_(Quote.starts_at >= func.now(), and_(travelling, Quote.ends_at >= func.now()))
    reservation_checkout = aliased(Checkout)
    statement = (
        customer_reservation_status(user_id)
        .outerjoin(reservation_checkout, reservation_checkout.request_id == Booking.request_id)
        .outerjoin(CheckoutQuote, CheckoutQuote.id == reservation_checkout.id)
        .outerjoin(VehicleModel, checkout_vehicle())
        .outerjoin(BookingJourney, BookingJourney.booking_id == Booking.id)
        .add_columns(
            Booking.id.label("booking_id"),
            func.coalesce(Inspection.started_at, Quote.starts_at).label("display_at"),
            case((in_progress, "in_progress"), else_="scheduled").label("status"),
            CheckoutQuote.details["vehicle_description"].as_string().label("vehicle_description"),
            ProviderRate.modality,
            VehicleModel.photo_key,
            Inspection.revision.label("inspection_revision"),
            Inspection.status.label("inspection_status"),
            case((in_progress, Inspection.started_at), else_=func.coalesce(
                BookingJourney.arrived_at, BookingJourney.departed_at, Booking.confirmed_at,
            )).label("journey_status_at"),
            BookingJourney.departed_at.is_not(None).label("departed"), BookingJourney.arrived_at.is_not(None).label("arrived"),
        )
        .where(or_(in_progress, and_(Inspection.id.is_(None), upcoming_or_travelling)))
        .order_by(Inspection.started_at.desc().nulls_last(), Quote.starts_at, Booking.id)
    )
    reservations = []
    for row in (await db.execute(statement)).mappings():
        reservation = dict(row)
        reservation["vehicle_photo_url"] = photo_url(reservation.pop("photo_key"))
        reservation["journey_status"] = journey_status(inspection_status=reservation.pop("inspection_status"),
                                                       departed=reservation.pop("departed"), arrived=reservation.pop("arrived"))
        reservations.append(reservation)
    return reservations


async def recently_published_reports(db: AsyncSession, user_id: UUID):
    statement = (
        customer_reservation_status(user_id)
        .with_only_columns(Booking.id.label("booking_id"), Inspection.service_name, Inspection.submitted_at)
        .where(Inspection.status == "submitted")
        .order_by(Inspection.submitted_at.desc(), Inspection.id.desc())
        .limit(20)
    )
    return (await db.execute(statement)).mappings().all()


async def latest_report(db: AsyncSession, user_id: UUID) -> dict | None:
    """Resumen del informe más reciente para el widget de la pantalla de inicio."""
    reservation_checkout = aliased(Checkout)
    row = (await db.execute(
        customer_reservation_status(user_id)
        .with_only_columns(Booking.id, Inspection.answers, InspectionTemplate.fields, Inspection.vehicle_class_name,
                           CheckoutQuote.details["vehicle_description"].as_string().label("vehicle"))
        .join(InspectionTemplate, InspectionTemplate.id == Inspection.template_id)
        .outerjoin(reservation_checkout, reservation_checkout.request_id == Booking.request_id)
        .outerjoin(CheckoutQuote, CheckoutQuote.id == reservation_checkout.id)
        .where(Inspection.status == "submitted").order_by(Inspection.submitted_at.desc(), Inspection.id.desc()).limit(1)
    )).one_or_none()
    if row is None:
        return None
    values = [row.answers.get(field["key"], {}).get("value") for field in row.fields if field["kind"] == "check"]
    return {"booking_id": row.id, "vehicle_description": row.vehicle or row.vehicle_class_name,
            "vehicle_class": row.vehicle_class_name, "passed": values.count("pass"), "failed": values.count("fail")}
