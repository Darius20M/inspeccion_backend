from uuid import UUID
from sqlalchemy import text

from fastapi import APIRouter, Depends, Response
from sqlalchemy import and_, case, func, or_, select

from app.api.dependencies import Database
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import (
    CurrentUser,
    PlatformAdmin,
    auth_ip_budget,
)
from app.modules.bookings.models.booking import Booking
from app.modules.catalog.models.service_type import VehicleClass
from app.modules.catalog.routers.service_type import PageLimit
from app.modules.inspections.models.inspection import Inspection, InspectionTemplate
from app.modules.inspections.repositories.inspection import inspection_access
from app.modules.inspections.schemas.inspection import (
    ActiveInspectionView,
    ActiveReservationView,
    DraftUpdate,
    InspectionView,
    ReportView,
    SubmitInspection,
    TemplateInput,
    TemplateView,
)
from app.modules.inspections.services.inspection import (
    publish_template,
    require_inspection,
    save_draft,
    start_inspection,
    submit_inspection,
    template_view,
    view_inspection,
)
from app.modules.inspections.services.report import read_report, retry_report
from app.modules.pricing.models.rate import ProviderRate, Quote
from app.modules.requests.models.inspection_request import InspectionRequest

router = APIRouter(tags=["inspections"], dependencies=[Depends(auth_ip_budget)])


def _customer_reservation_status(user_id: UUID):
    return (
        select(Booking.request_id, VehicleClass.name.label("vehicle_class"))
        .select_from(Booking)
        .join(InspectionRequest, InspectionRequest.id == Booking.request_id)
        .join(Quote, Quote.id == InspectionRequest.quote_id)
        .join(ProviderRate, ProviderRate.id == Quote.rate_id)
        .join(VehicleClass, VehicleClass.id == ProviderRate.vehicle_class_id)
        .outerjoin(Inspection, Inspection.booking_id == Booking.id)
        .where(Quote.customer_id == user_id, InspectionRequest.status == "confirmed")
    )


@router.get("/me/active-reservations", response_model=list[ActiveReservationView])
async def active_customer_reservations(db: Database, identity: CurrentUser):
    in_progress = Inspection.status == "draft"
    statement = (
        _customer_reservation_status(identity.user.id)
        .add_columns(
            func.coalesce(Inspection.started_at, Quote.starts_at).label("display_at"),
            case((in_progress, "in_progress"), else_="scheduled").label("status"),
        )
        .where(or_(in_progress, and_(Inspection.id.is_(None), Quote.starts_at >= func.now())))
        .order_by(Inspection.started_at.desc().nulls_last(), Quote.starts_at, Booking.id)
    )
    return [ActiveReservationView(**row) for row in (await db.execute(statement)).mappings()]


@router.get("/me/active-inspection", response_model=ActiveInspectionView, responses={204: {"description": "No active inspection"}})
async def active_customer_inspection(db: Database, identity: CurrentUser):
    statement = (
        _customer_reservation_status(identity.user.id)
        .add_columns(Inspection.started_at)
        .where(Inspection.status == "draft")
        .order_by(Inspection.started_at.desc(), Inspection.id.desc())
        .limit(1)
    )
    row = (await db.execute(statement)).mappings().one_or_none()
    return ActiveInspectionView(**row) if row is not None else Response(status_code=204)


@router.post("/admin/service-types/{service_id}/inspection-templates", response_model=TemplateView)
async def add_inspection_template(service_id: UUID, data: TemplateInput, db: Database, identity: PlatformAdmin):
    return await publish_template(db, service_id, data, identity.user.id)


@router.get("/admin/service-types/{service_id}/inspection-templates", response_model=list[TemplateView])
async def inspection_templates(
    service_id: UUID, db: Database, identity: PlatformAdmin, before_version: int | None = None, limit: PageLimit = 30,
):
    query = select(InspectionTemplate).where(InspectionTemplate.service_type_id == service_id)
    if before_version is not None:
        query = query.where(InspectionTemplate.version < before_version)
    rows = (await db.scalars(query.order_by(InspectionTemplate.version.desc()).limit(limit))).all()
    return [template_view(row) for row in rows]


@router.post("/bookings/{booking_id}/inspection/start", status_code=201, response_model=InspectionView)
async def begin_inspection(booking_id: UUID, response: Response, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    access = await inspection_access(db, actor.id, Booking.id == booking_id, write=True)
    inspection, created = await start_inspection(db, access, actor.id)
    if not created:
        response.status_code = 200
    return await view_inspection(db, inspection)


@router.get("/bookings/{booking_id}/inspection", response_model=InspectionView)
async def read_booking_inspection(booking_id: UUID, db: Database, identity: CurrentUser):
    access = await inspection_access(db, identity.user.id, Booking.id == booking_id)
    return await view_inspection(db, require_inspection(access))


@router.get("/inspections/{inspection_id}", response_model=InspectionView)
async def read_inspection(inspection_id: UUID, db: Database, identity: CurrentUser):
    access = await inspection_access(db, identity.user.id, Inspection.id == inspection_id)
    return await view_inspection(db, require_inspection(access))


@router.patch("/inspections/{inspection_id}", response_model=InspectionView)
async def save_inspection(inspection_id: UUID, data: DraftUpdate, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    access = await inspection_access(db, actor.id, Inspection.id == inspection_id, write=True)
    return await view_inspection(db, await save_draft(db, access, data, actor.id))


@router.post("/inspections/{inspection_id}/submit", response_model=InspectionView)
async def finish_inspection(inspection_id: UUID, data: SubmitInspection, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    access = await inspection_access(db, actor.id, Inspection.id == inspection_id, write=True)
    inspection = await submit_inspection(db, access, data.revision, actor.id)
    await db.execute(text("SELECT pg_notify('evaluator_realtime', 'refresh')"))
    return await view_inspection(db, inspection)


@router.get("/inspections/{inspection_id}/report", response_model=ReportView)
async def inspection_report(inspection_id: UUID, db: Database, identity: CurrentUser):
    access = await inspection_access(db, identity.user.id, Inspection.id == inspection_id)
    return await read_report(db, access)


@router.post("/inspections/{inspection_id}/report/retry", response_model=ReportView)
async def requeue_inspection_report(inspection_id: UUID, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    access = await inspection_access(db, actor.id, Inspection.id == inspection_id, write=True)
    return await retry_report(db, access, actor.id)
