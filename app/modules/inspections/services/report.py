from datetime import UTC, timedelta
from hashlib import sha256
from io import BytesIO
from logging import getLogger
from uuid import UUID
from xml.sax.saxutils import escape

from fastapi import HTTPException
from PIL import Image
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Image as PdfImage
from reportlab.platypus import LayoutError, Paragraph, SimpleDocTemplate, Spacer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.config import get_settings
from app.core.security import now
from app.integrations.storage import client as storage
from app.modules.auth.repositories.authentication import audit
from app.modules.bookings.models.booking import Booking
from app.modules.inspections.models.inspection import Inspection, InspectionTemplate
from app.modules.inspections.models.report import InspectionReport
from app.modules.inspections.repositories.inspection import InspectionAccess
from app.modules.inspections.schemas.inspection import ReportView
from app.modules.inspections.services.inspection import (
    get_latest_report,
    require_inspection,
)
from app.modules.requests.repositories.inspection_request import request_records
from app.modules.storage.models.evidence import Evidence
from app.modules.storage.services.evidence import photo_key, unavailable_storage

CHECK_LABELS = {"pass": "Conforme", "fail": "Requiere atención", "not_applicable": "No aplica"}
MAX_REPORT_ATTEMPTS = 6
MAX_REPORT_DOWNLOAD_BYTES = 24 * 1024 * 1024


def report_key(report: InspectionReport) -> str:
    return storage.object_key(report.inspection_id, "reports", f"{report.id}-v{report.version}.pdf")


def report_view(report: InspectionReport) -> ReportView:
    url = None
    if report.status == "ready":
        try:
            url = storage.download_url(report_key(report), f"inspeccion-{report.inspection_id}-v{report.version}.pdf",
                                       get_settings().storage_url_ttl_seconds)
        except storage.StorageUnavailable:
            raise unavailable_storage() from None
    return ReportView(
        id=report.id, version=report.version, status=report.status,
        ready_at=report.ready_at.astimezone(UTC) if report.ready_at else None, size_bytes=report.size_bytes,
        sha256=report.sha256, download_url=url,
    )


async def inspection_report_row(db: AsyncSession, access: InspectionAccess, *, lock: bool = False) -> InspectionReport:
    inspection = require_inspection(access)
    report = await get_latest_report(db, inspection.id, lock=lock)
    if report is None:
        raise HTTPException(404, detail={"code": "INSPECTION_REPORT_NOT_FOUND"})
    return report


async def read_report(db: AsyncSession, access: InspectionAccess) -> ReportView:
    return report_view(await inspection_report_row(db, access))


async def read_report_file(db: AsyncSession, access: InspectionAccess) -> bytes:
    report = await inspection_report_row(db, access)
    if report.status != "ready":
        raise HTTPException(409, detail={"code": "INSPECTION_REPORT_PENDING" if report.status == "pending"
                                        else "INSPECTION_REPORT_FAILED"})
    if not report.size_bytes or report.size_bytes > MAX_REPORT_DOWNLOAD_BYTES:
        raise unavailable_storage()
    key, size, checksum = report_key(report), report.size_bytes, report.sha256
    await db.commit()  # Release the connection before awaiting private storage.
    try:
        contents = await run_in_threadpool(storage.read_object, key, size)
    except (storage.StorageUnavailable, storage.ObjectMissing, storage.InvalidObjectSize):
        raise unavailable_storage() from None
    if sha256(contents).hexdigest() != checksum:
        raise unavailable_storage()
    return contents


async def retry_report(db: AsyncSession, access: InspectionAccess, actor_id: UUID) -> ReportView:
    report = await inspection_report_row(db, access, lock=True)
    if report.status == "failed":
        report.status = "pending"
        report.attempts = 0
        report.next_attempt_at = now()
        audit(db, "inspection_report_requeued", actor_id, report.id)
    return report_view(report)


def thumbnail(evidence: Evidence) -> PdfImage:
    contents = storage.read_object(photo_key(evidence), evidence.uploaded_size)
    if sha256(contents).hexdigest() != evidence.verified_sha256:
        raise ValueError("Verified evidence checksum changed")
    with Image.open(BytesIO(contents), formats=["JPEG"]) as photo:
        photo.thumbnail((640, 640))
        buffer = BytesIO()
        photo.save(buffer, format="JPEG", quality=78)
        width, height = photo.size
    buffer.seek(0)
    scale = min(1, 450 / width, 270 / height)
    return PdfImage(buffer, width=width * scale, height=height * scale, hAlign="LEFT")


def build_report(
    inspection: Inspection, template: InspectionTemplate, report: InspectionReport,
    provider_name: str, evaluator_name: str, photos: list[Evidence],
) -> tuple[int, str]:
    styles = getSampleStyleSheet()
    styles["Title"].textColor = colors.HexColor("#183451")
    body = styles["BodyText"]
    story = [Paragraph("Informe de inspección vehicular", styles["Title"])]

    def add_line(value: str) -> None:
        story.append(Paragraph(escape(value).replace("\n", "<br/>"), body))

    add_line(template.title)
    add_line(f"Servicio: {inspection.service_name} · Vehículo: {inspection.vehicle_class_name}")
    add_line(f"Proveedor: {provider_name}")
    add_line(f"Evaluador: {evaluator_name}")
    if inspection.vin is not None:
        add_line(f"VIN: {inspection.vin}")
    if inspection.odometer_km is not None:
        add_line(f"Kilometraje observado: {inspection.odometer_km} km")
    add_line(f"Finalizada: {inspection.submitted_at.astimezone(UTC):%Y-%m-%d %H:%M} UTC")
    add_line(f"Inspección: {inspection.id} · Informe v{report.version} · Plantilla v{template.version}")
    story.append(Spacer(1, 14))
    story.append(Paragraph("Checklist", styles["Heading2"]))
    for field in template.fields:
        answer = inspection.answers.get(field["key"])
        value = answer["value"] if answer is not None else "Sin respuesta"
        value = CHECK_LABELS.get(value, value) if field["kind"] == "check" else value
        add_line(f'{field["label"]}: {value}')
        if answer and answer.get("note"):
            add_line(f'Observación: {answer["note"]}')
    if inspection.notes:
        story.append(Paragraph("Observaciones generales", styles["Heading2"]))
        add_line(inspection.notes)
    if photos:
        story.append(Paragraph("Evidencia fotográfica", styles["Heading2"]))
    for index, evidence in enumerate(photos, start=1):
        add_line(f"Foto {index}" + (f" · {evidence.caption}" if evidence.caption else ""))
        story.extend((thumbnail(evidence), Spacer(1, 8)))

    output = BytesIO()
    document = SimpleDocTemplate(output, pagesize=A4, title="Informe de inspección vehicular",
                                 author="Inspección Vehicular", leftMargin=48, rightMargin=48)
    document.build(story)
    result = output.getvalue()
    storage.write_object(report_key(report), result, "application/pdf")
    return len(result), sha256(result).hexdigest()


async def render_pending_report(db: AsyncSession) -> bool:
    report = await db.scalar(select(InspectionReport).where(
        InspectionReport.status == "pending", InspectionReport.next_attempt_at <= now(),
    ).order_by(InspectionReport.next_attempt_at).limit(1).with_for_update(skip_locked=True))
    if report is None:
        return False

    inspection = await db.get(Inspection, report.inspection_id)
    template = await db.get(InspectionTemplate, inspection.template_id)
    reservation = (await db.execute(request_records().where(Booking.id == inspection.booking_id))).one()
    request, _, _, booking, _ = reservation
    photos = (await db.scalars(select(Evidence).where(
        Evidence.inspection_id == inspection.id, Evidence.status == "verified",
    ).order_by(Evidence.verified_at, Evidence.id))).all()
    try:
        size, digest = await run_in_threadpool(build_report, inspection, template, report,
                                               request.provider_name, booking.evaluator_name, list(photos))
    except (storage.StorageUnavailable, storage.ObjectMissing, storage.InvalidObjectSize, OSError, ValueError,
            LayoutError) as error:
        report.attempts += 1
        if report.attempts >= MAX_REPORT_ATTEMPTS:
            report.status = "failed"
        else:
            report.next_attempt_at = now() + timedelta(seconds=min(300, 5 * 2 ** (report.attempts - 1)))
        getLogger(__name__).warning("Inspection report generation failed (%s)", type(error).__name__)
    else:
        report.status = "ready"
        report.size_bytes = size
        report.sha256 = digest
        report.ready_at = now()
        audit(db, "inspection_report_ready", None, report.id)
    return True
