from datetime import UTC, timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.auth.repositories.authentication import audit
from app.modules.bookings.services.journey import notify_progress, read_journey
from app.modules.catalog.models.service_type import ServiceType, VehicleClass
from app.modules.checkout.models.checkout import CheckoutOffer, CheckoutQuote
from app.modules.companies.services.alerts import alert_managers
from app.modules.customers.services.alerts import email_report
from app.modules.inspections.models.inspection import Inspection, InspectionTemplate
from app.modules.inspections.models.report import InspectionReport
from app.modules.inspections.repositories.inspection import InspectionAccess
from app.modules.inspections.schemas.inspection import (
    DraftUpdate,
    InspectionView,
    TemplateInput,
    TemplateView,
)
from app.modules.inspections.twin import mapped, model_key, part_matches
from app.modules.notifications.services.push import journey_push
from app.modules.payments.services.payment import capture_request
from app.modules.storage.models.evidence import Evidence
from app.modules.vehicles.schemas.intelligence import VehicleIntelligence
from app.modules.vehicles.services.intelligence import cached_intelligence, lookup_intelligence
from app.modules.vehicles.services.intelligence_data import related_findings, with_recommendations

# Saved answers are grouped so the tracking card changes at most once per minute.
CARD_PROGRESS_SECONDS = 60
CHECK_VALUES = {"pass", "fail", "not_applicable"}


def template_view(template: InspectionTemplate) -> TemplateView:
    return TemplateView(id=template.id, service_type_id=template.service_type_id, version=template.version,
                        title=template.title, fields=[mapped(f) for f in template.fields], required_photos=template.required_photos)


async def current_template(db: AsyncSession, service_id: UUID) -> InspectionTemplate:
    row = await db.scalar(select(InspectionTemplate).where(
        InspectionTemplate.service_type_id == service_id, InspectionTemplate.current.is_(True),
    ))
    if row is None:
        raise HTTPException(409, detail={"code": "CHECKLIST_TEMPLATE_REQUIRED"})
    return row


async def publish_template(db: AsyncSession, service_id: UUID, data: TemplateInput, actor_id: UUID) -> TemplateView:
    service = await db.get(ServiceType, service_id, with_for_update=True)
    if not service:
        raise HTTPException(404, detail={"code": "SERVICE_TYPE_NOT_FOUND"})
    latest = await db.scalar(select(InspectionTemplate).where(
        InspectionTemplate.service_type_id == service_id, InspectionTemplate.current.is_(True),
    ))
    fields = [mapped(f) for f in data.model_dump(mode="json")["fields"]]
    version = 1
    if latest is not None:
        if (latest.title, [mapped(f) for f in latest.fields], latest.required_photos) == (data.title, fields, data.required_photos):
            return template_view(latest)
        version = latest.version + 1
        latest.current = False
        await db.flush()
    template = InspectionTemplate(
        service_type_id=service_id, version=version, title=data.title, fields=fields,
        required_photos=data.required_photos, current=True, created_at=now(),
    )
    db.add(template)
    await db.flush()
    audit(db, "inspection_template_published", actor_id, template.id)
    return template_view(template)


def require_inspection(access: InspectionAccess) -> Inspection:
    if access.inspection is None:
        raise HTTPException(404, detail={"code": "INSPECTION_NOT_FOUND"})
    return access.inspection


def editable_inspection(access: InspectionAccess, revision: int | None = None) -> Inspection:
    inspection = require_inspection(access)
    if inspection.status != "draft" or access.record.block.status != "in_progress":
        raise HTTPException(409, detail={"code": "INSPECTION_NOT_EDITABLE"})
    if revision is not None and inspection.revision != revision:
        raise HTTPException(409, detail={"code": "INSPECTION_REVISION_CHANGED",
                                         "current_revision": inspection.revision})
    return inspection


async def start_inspection(db: AsyncSession, access: InspectionAccess, actor_id: UUID) -> tuple[Inspection, bool]:
    if access.inspection is not None:
        return access.inspection, False
    record = access.record
    timestamp = now()
    if record.block.status != "confirmed":
        raise HTTPException(409, detail={"code": "INSPECTION_CANNOT_START"})
    if timestamp < record.quote.starts_at and not (
        await read_journey(db, record.booking.id, actor_id)
    ).can_start_inspection(timestamp):
        raise HTTPException(409, detail={"code": "INSPECTION_CANNOT_START"})
    template = await current_template(db, record.rate.service_type_id)
    service = await db.get(ServiceType, record.rate.service_type_id)
    vehicle = await db.get(VehicleClass, record.rate.vehicle_class_id)
    checkout_details = await db.scalar(
        select(CheckoutQuote.details).join(CheckoutOffer, CheckoutOffer.checkout_id == CheckoutQuote.id)
        .where(CheckoutOffer.booking_quote_id == record.quote.id),
    ) or {}
    inspection = Inspection(
        booking_id=record.booking.id, template_id=template.id, service_name=service.name,
        twin_model=model_key(vehicle.code, vehicle.name), vehicle_class_name=vehicle.name, status="draft", answers={}, revision=1, started_at=timestamp,
        vin=checkout_details.get("vin"), vehicle_intelligence=checkout_details.get("vehicle_intelligence"),
        customer_vehicle_details=checkout_details.get("vehicle_details"),
    )
    record.block.status = "in_progress"
    db.add(inspection)
    await db.flush()
    await journey_push(db, record.quote.customer_id, record.booking.id, "in_progress")
    audit(db, "inspection_started", actor_id, inspection.id)
    return inspection, True


async def get_latest_report(db: AsyncSession, inspection_id: UUID, *, lock: bool = False) -> InspectionReport | None:
    query = select(InspectionReport).where(InspectionReport.inspection_id == inspection_id).order_by(
        InspectionReport.version.desc(),
    ).limit(1)
    if lock:
        query = query.with_for_update()
    return await db.scalar(query)


async def evidence_count(db: AsyncSession, inspection_id: UUID, status: str) -> int:
    return await db.scalar(select(func.count(Evidence.id)).where(
        Evidence.inspection_id == inspection_id, Evidence.status == status,
    ))


async def view_inspection(db: AsyncSession, inspection: Inspection) -> InspectionView:
    template = await db.get(InspectionTemplate, inspection.template_id)
    report = await get_latest_report(db, inspection.id) if inspection.status == "submitted" else None
    info = with_recommendations(VehicleIntelligence.model_validate(inspection.vehicle_intelligence)) if inspection.vehicle_intelligence else None
    visual_model = inspection.twin_model or model_key(inspection.vehicle_class_name)
    return InspectionView(
        id=inspection.id, booking_id=inspection.booking_id, status=inspection.status, revision=inspection.revision,
        model_key=visual_model, supports_part_links=visual_model == "sedan-v1",
        live_field=inspection.live_field if inspection.status == "draft" else None,
        template=template_view(template), answers=inspection.answers, notes=inspection.notes,
        vin=inspection.vin, odometer_km=inspection.odometer_km,
        vehicle_intelligence=info, customer_vehicle_details=inspection.customer_vehicle_details,
        smart_checks=inspection.smart_checks or {},
        related_vehicle_findings=related_findings(info, template.fields, inspection.answers) if info and report else [],
        started_at=inspection.started_at.astimezone(UTC),
        submitted_at=inspection.submitted_at.astimezone(UTC) if inspection.submitted_at else None,
        progress_at=inspection.progress_at.astimezone(UTC) if inspection.progress_at else None,
        verified_photos=await evidence_count(db, inspection.id, "verified"),
        report_status=report.status if report else None,
    )


def valid_answer(kind: str, value: int | str) -> bool:
    if kind == "integer":
        return type(value) is int and 0 <= value <= 100_000_000
    if kind == "check":
        return value in CHECK_VALUES
    return isinstance(value, str)


async def validate_links(db: AsyncSession, inspection: Inspection, answers: dict):
    links = {UUID(photo) for item in answers.values() for photo in item.get("evidence_ids", [])}
    if links:
        valid = await db.scalars(select(Evidence.id).where(
            Evidence.inspection_id == inspection.id, Evidence.status == "verified", Evidence.id.in_(links)))
        if set(valid) != links:
            raise HTTPException(422, detail={"code": "INVALID_EVIDENCE_LINK"})


async def save_draft(db: AsyncSession, access: InspectionAccess, data: DraftUpdate, actor_id: UUID) -> Inspection:
    inspection = editable_inspection(access, data.revision)
    template = await db.get(InspectionTemplate, inspection.template_id)
    fields = {field["key"]: field for field in template.fields}
    visual_model = inspection.twin_model or model_key(inspection.vehicle_class_name)
    answers = dict(inspection.answers)
    for key, answer in data.answers.items():
        if key not in fields or (answer is not None and not valid_answer(fields[key]["kind"], answer.value)):
            raise HTTPException(422, detail={"code": "CHECKLIST_ANSWER_INVALID", "field": key})
        if answer is None:
            answers.pop(key, None)
        else:
            updated = answer.model_dump(mode="json")
            previous = answers.get(key, {})
            for prop in ("severity", "recommendation", "evidence_ids", "part_id"):
                if prop not in answer.model_fields_set and prop in previous:
                    updated[prop] = previous[prop]
            if fields[key]["kind"] != "check" or answer.value != "fail":
                updated.pop("severity", None)
                updated.pop("recommendation", None)
                updated.pop("part_id", None)
            elif updated.get("part_id") and not part_matches(visual_model, fields[key], updated["part_id"]):
                raise HTTPException(422, detail={"code": "INSPECTION_PART_INVALID", "field": key})
            answers[key] = updated
    await validate_links(db, inspection, answers)
    if "live_field" in data.model_fields_set:
        if data.live_field is not None and data.live_field not in fields:
            raise HTTPException(422, detail={"code": "INVALID_LIVE_FIELD"})
        inspection.live_field = data.live_field
    inspection.progress_at = now()
    recorded_changed = answers.keys() != inspection.answers.keys()
    inspection.answers = answers
    if "notes" in data.model_fields_set:
        inspection.notes = data.notes
    if "vin" in data.model_fields_set and inspection.vin != data.vin:
        inspection.vin = data.vin
        inspection.vehicle_intelligence = await cached_intelligence(db, data.vin) if data.vin else None
        inspection.customer_vehicle_details = None
        inspection.smart_checks = None
    elif inspection.vin and inspection.vehicle_intelligence is None and ("vin" in data.model_fields_set or data.smart_checks):
        inspection.vehicle_intelligence = await cached_intelligence(db, inspection.vin)
    if data.smart_checks:
        info = inspection.vehicle_intelligence
        recommendations = with_recommendations(VehicleIntelligence.model_validate(info)).recommendations if info else []
        if data.smart_checks.keys() - {item.key for item in recommendations}:
            raise HTTPException(422, detail={"code": "INSPECTION_SUGGESTION_INVALID"})
        inspection.smart_checks = {**(inspection.smart_checks or {}), **data.smart_checks}
    if "odometer_km" in data.model_fields_set:
        inspection.odometer_km = data.odometer_km
    inspection.revision += 1
    await notify_progress(db)
    if recorded_changed:
        window, elapsed = divmod(int(inspection.progress_at.timestamp()), CARD_PROGRESS_SECONDS)
        await journey_push(db, access.record.quote.customer_id, inspection.booking_id, f"progress:{window}",
                           delay=timedelta(seconds=CARD_PROGRESS_SECONDS - elapsed))
    audit(db, "inspection_draft_saved", actor_id, inspection.id)
    return inspection


async def submit_inspection(
    db: AsyncSession, access: InspectionAccess, revision: int, actor_id: UUID,
) -> Inspection:
    inspection = require_inspection(access)
    if inspection.status == "submitted":
        return inspection
    editable_inspection(access, revision)
    template = await db.get(InspectionTemplate, inspection.template_id)
    missing = [field["key"] for field in template.fields
               if field["required"] and field["key"] not in inspection.answers]
    if missing:
        raise HTTPException(422, detail={"code": "CHECKLIST_INCOMPLETE", "missing_fields": missing})
    if await evidence_count(db, inspection.id, "uploading"):
        raise HTTPException(409, detail={"code": "INSPECTION_UPLOADS_PENDING"})
    if await evidence_count(db, inspection.id, "verified") < template.required_photos:
        raise HTTPException(422, detail={"code": "INSPECTION_PHOTOS_REQUIRED",
                                         "required_photos": template.required_photos})
    if inspection.vin and inspection.vehicle_intelligence is None:
        _, info = await lookup_intelligence(db, inspection.vin)
        inspection.vehicle_intelligence = info.model_dump(mode="json") if info else None
    await validate_links(db, inspection, inspection.answers)
    inspection.live_field = None
    await capture_request(db, access.record.request.id)
    timestamp = now()
    inspection.status = "submitted"
    inspection.submitted_at = timestamp
    inspection.revision += 1
    access.record.block.status = "completed"
    db.add(InspectionReport(inspection_id=inspection.id, version=1, status="pending", attempts=0,
                            next_attempt_at=timestamp))
    audit(db, "inspection_submitted", actor_id, inspection.id)
    await email_report(db, access.record.request.id)
    await alert_managers(db, access.record.request.company_id, "report", "company_report", inspection.id, exclude=actor_id)
    return inspection
