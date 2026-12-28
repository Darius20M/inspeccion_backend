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

from app.core.config import BRAND_ASSETS, get_settings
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
from app.modules.notifications.services.push import enqueue_push, journey_push
from app.modules.requests.repositories.inspection_request import request_records
from app.modules.storage.models.evidence import Evidence
from app.modules.storage.services.evidence import photo_key, unavailable_storage
from app.modules.vehicles.schemas.intelligence import VehicleIntelligence
from app.modules.vehicles.services.intelligence_data import related_findings, with_recommendations
from app.modules.inspections.twin import SEDAN_PARTS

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


def intelligence_sections(inspection: Inspection, template: InspectionTemplate):
    info = with_recommendations(VehicleIntelligence.model_validate(inspection.vehicle_intelligence))
    yield "Identificación vehicular", [
        " ".join(str(value) for value in (info.make, info.model, info.year, info.details.trim) if value),
        f"VIN {info.vin} · Formato del VIN válido",
        *[f"{item.label}: {item.value}" for item in info.identity],
    ]
    client_details = inspection.customer_vehicle_details or {}
    yield "Datos indicados por el cliente", [
        f"{label}: {client_details[key]}" for key, label in (
            ("trim", "Versión"), ("body", "Carrocería"), ("fuel", "Combustible"), ("engine", "Motorización"),
            ("transmission", "Transmisión"), ("drive", "Tracción"),
        ) if client_details.get(key)
    ]
    yield "Especificaciones técnicas", [
        f"{item.label}: {item.value}" + (f" · Referencia de prueba NHTSA: {item.reference}" if item.reference else "")
        for item in info.specifications
    ]
    yield "Seguridad del modelo (NHTSA)", ([info.rating_variant] if info.rating_variant and info.ratings else []) + [
        f"{item.label}: {item.stars}/5" for item in info.ratings
    ]
    yield "Equipamiento reportado de fábrica", [f"{item.label}: {item.value}" for item in info.factory_equipment]
    yield "Consumo estimado según datos de referencia de la EPA", [f"{item.label}: {item.value}" for item in info.consumption]
    if info.tire_reference:
        yield "Neumáticos y presión de referencia (NHTSA)", [
            *(f"{item.label}: {item.value} · {item.reference}" for item in info.tire_reference),
            "Para este vehículo, verifica la etiqueta de la puerta o el manual del fabricante.",
        ]
    campaigns = []
    for item in info.recalls:
        year = f" ({item.year})" if item.year else ""
        campaigns.append(f"{item.component} · {item.code}{year}")
        campaigns.extend(value for value in (item.summary, item.risk, item.remedy) if value)
        if item.superseded_by:
            campaigns.append(f"Sustituida por {item.superseded_by}")
    if campaigns:
        campaigns.append("Verifica la aplicabilidad y el estado de reparación mediante el VIN en el sitio de NHTSA.")
    yield "Campañas de seguridad del modelo", campaigns
    complaints = [f"{item.component}: {item.count} reportes" for item in info.complaints]
    if complaints:
        complaints.append("Reportes de propietarios del mismo modelo y año. No son fallas confirmadas del vehículo inspeccionado.")
    yield "Antecedentes técnicos del modelo", complaints
    labels = {"pass": "Verificado sin anomalías", "fail": "Anomalía detectada", "unverified": "No verificado"}
    findings = []
    for item in related_findings(info, template.fields, inspection.answers):
        context = [f"Campañas {', '.join(item.recall_codes)} · Aplicabilidad pendiente de confirmar"] if item.recall_codes else []
        if item.complaints is not None:
            context.append(f"{item.complaints} reportes del modelo")
        findings.append(f"{item.component}: {labels[item.result]} · {' · '.join(context)}")
    yield "Hallazgos relacionados", findings
    recorded = inspection.smart_checks or {}
    yield "Verificación física de puntos sugeridos", [
        f"{item.component}: {labels[recorded[item.key]]}" for item in info.recommendations if item.key in recorded
    ]
    yield "Fuentes", [f"{', '.join(info.sources)} · Consulta {info.checked_at.astimezone(UTC):%Y-%m-%d %H:%M} UTC"]


def build_report(
    inspection: Inspection, template: InspectionTemplate, report: InspectionReport,
    provider_name: str, evaluator_name: str, photos: list[Evidence],
) -> tuple[int, str]:
    styles = getSampleStyleSheet()
    styles["Title"].textColor = colors.HexColor("#18181B")
    body = styles["BodyText"]
    story = [
        PdfImage(str(BRAND_ASSETS / "chequeao-dark.png"), width=116, height=30, kind="proportional"),
        Spacer(1, 12),
        Paragraph("Informe de inspección vehicular", styles["Title"]),
    ]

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
        if answer:
            severity = {"minor": "Leve", "moderate": "Moderada", "critical": "Crítica"}.get(answer.get("severity"))
            if severity:
                add_line(f"Gravedad: {severity}")
            part = SEDAN_PARTS.get(answer.get("part_id"))
            if part:
                add_line(f'Pieza: {part["label"]}')
            if answer.get("recommendation"):
                add_line(f'Recomendación: {answer["recommendation"]}')
            refs = [str(n) for n, photo in enumerate(photos, 1) if str(photo.id) in answer.get("evidence_ids", [])]
            if refs:
                add_line("Evidencias: " + ", ".join("Foto " + n for n in refs))
    if inspection.notes:
        story.append(Paragraph("Observaciones generales", styles["Heading2"]))
        add_line(inspection.notes)
    if photos:
        story.append(Paragraph("Evidencia fotográfica", styles["Heading2"]))
    for index, evidence in enumerate(photos, start=1):
        add_line(f"Foto {index}" + (f" · {evidence.caption}" if evidence.caption else ""))
        story.extend((thumbnail(evidence), Spacer(1, 8)))
    if inspection.vehicle_intelligence:
        story.append(Paragraph("Inteligencia vehicular", styles["Heading2"]))
        add_line("Información técnica y antecedentes del modelo, obtenidos de fuentes externas.")
        add_line("La validación describe la estructura del VIN. La inspección física se informa por separado.")
        for title, lines in intelligence_sections(inspection, template):
            if lines:
                story.append(Paragraph(escape(title), styles["Heading3"]))
                for line in lines:
                    add_line(line)
        lookup_url = inspection.vehicle_intelligence.get("recall_check_url")
        if lookup_url and inspection.vin and lookup_url == f"https://www.nhtsa.gov/recalls?vin={inspection.vin}":
            story.append(Paragraph(f'<link href="{lookup_url}" color="#183451">Consultar VIN en NHTSA</link>', body))

    output = BytesIO()
    document = SimpleDocTemplate(output, pagesize=A4, title="Informe de inspección vehicular",
                                 author="CHEQUEAO", leftMargin=48, rightMargin=48)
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
    request, quote, _, booking, _ = reservation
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
        await enqueue_push(db, {quote.customer_id}, "report", booking.id)
        await journey_push(db, quote.customer_id, booking.id, "report")
    return True
