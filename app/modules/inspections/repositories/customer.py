from uuid import UUID

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.bookings.models.booking import Booking
from app.modules.catalog.models.service_type import VehicleClass
from app.modules.checkout.repositories.customer_confirmation import awaiting_customer_confirmation
from app.modules.inspections.models.inspection import Inspection
from app.modules.pricing.models.rate import ProviderRate, Quote
from app.modules.requests.models.inspection_request import InspectionRequest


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
    statement = (
        customer_reservation_status(user_id)
        .add_columns(
            Booking.id.label("booking_id"),
            func.coalesce(Inspection.started_at, Quote.starts_at).label("display_at"),
            case((in_progress, "in_progress"), else_="scheduled").label("status"),
        )
        .where(or_(in_progress, and_(Inspection.id.is_(None), Quote.starts_at >= func.now())))
        .order_by(Inspection.started_at.desc().nulls_last(), Quote.starts_at, Booking.id)
    )
    return (await db.execute(statement)).mappings().all()


async def recently_published_reports(db: AsyncSession, user_id: UUID):
    statement = (
        customer_reservation_status(user_id)
        .with_only_columns(Booking.id.label("booking_id"), Inspection.service_name, Inspection.submitted_at)
        .where(Inspection.status == "submitted")
        .order_by(Inspection.submitted_at.desc(), Inspection.id.desc())
        .limit(20)
    )
    return (await db.execute(statement)).mappings().all()
