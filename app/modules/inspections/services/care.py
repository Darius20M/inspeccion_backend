"""Care plan and verifiable report links for a delivered inspection.

A finding is a checklist field the evaluator marked "fail". Its due date comes
from the severity the evaluator chose, so the plan needs no extra input from the
evaluator. Share links are bearer tokens: only their SHA-256 is stored, each one
pins the sealed report version it was created from, and the owner can revoke it.
"""
import re
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import HTTPException
from sqlalchemy import and_, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.config import get_settings
from app.core.security import now
from app.integrations.storage import client as storage
from app.modules.auth.repositories.authentication import audit
from app.modules.bookings.models.booking import Booking
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.checkout.models.checkout import Checkout, CheckoutQuote
from app.modules.checkout.repositories.customer_confirmation import awaiting_customer_confirmation
from app.modules.inspections.models.care import (
    InspectionCarePlan,
    InspectionFindingProgress,
    InspectionReportShare,
)
from app.modules.inspections.models.inspection import MAX_EVIDENCE, Inspection, InspectionTemplate
from app.modules.inspections.models.rating import InspectionRating
from app.modules.inspections.models.report import InspectionReport
from app.modules.inspections.schemas.care import (
    CareItem,
    CarePlanView,
    CreatedReportShare,
    PublicFinding,
    PublicPhoto,
    PublicReportView,
    ReportShareInput,
    ReportShareView,
)
from app.modules.inspections.services.inspection import get_latest_report
from app.modules.notifications.services.push import enqueue_push
from app.modules.pricing.models.rate import Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.repositories.inspection_request import request_records
from app.modules.storage.models.evidence import Evidence
from app.modules.storage.services.evidence import photo_key, unavailable_storage

DUE_DAYS = {"critical": 7, "moderate": 90, "minor": 180}
DEFAULT_DUE_DAYS = 90
REMINDER_LEAD = timedelta(days=14)
REMINDER_WINDOW = timedelta(days=210)
MAX_ACTIVE_SHARES = 20
TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]{32}$")
SCAN_INTERVAL = timedelta(minutes=10)
_next_scan: datetime | None = None


def failed_checks(fields: list[dict], answers: dict) -> list[tuple[dict, dict]]:
    return [(field, answers[field["key"]]) for field in fields
            if field["kind"] == "check" and answers.get(field["key"], {}).get("value") == "fail"]


def due_at(submitted_at: datetime, severity: str | None) -> datetime:
    return submitted_at + timedelta(days=DUE_DAYS.get(severity, DEFAULT_DUE_DAYS))


def remind_at(submitted_at: datetime, severity: str | None) -> datetime:
    due = due_at(submitted_at, severity)
    return due - min(REMINDER_LEAD, (due - submitted_at) / 2)


def utc(value: datetime | None) -> datetime | None:
    return value.astimezone(UTC) if value else None


async def customer_inspection(db: AsyncSession, inspection_id: UUID, customer_id: UUID, *,
                              lock: bool = False) -> Inspection:
    query = (
        request_records().with_only_columns(Inspection)
        .join(Inspection, Inspection.booking_id == Booking.id)
        .where(Inspection.id == inspection_id, Quote.customer_id == customer_id, Inspection.status == "submitted",
               ~awaiting_customer_confirmation(InspectionRequest.id))
    )
    if lock:
        query = query.with_for_update(of=Inspection)
    inspection = await db.scalar(query)
    if inspection is None:
        raise HTTPException(404, detail={"code": "INSPECTION_NOT_FOUND"})
    return inspection


async def care_plan(db: AsyncSession, inspection: Inspection) -> CarePlanView:
    template = await db.get(InspectionTemplate, inspection.template_id)
    plan = await db.get(InspectionCarePlan, inspection.id)
    progress = {row.field_key: row for row in await db.scalars(
        select(InspectionFindingProgress).where(InspectionFindingProgress.inspection_id == inspection.id))}
    items = []
    for field, answer in failed_checks(template.fields, inspection.answers):
        severity = answer.get("severity")
        resolved = progress.get(field["key"])
        items.append(CareItem(
            key=field["key"], label=field["label"], severity=severity, note=answer.get("note"),
            recommendation=answer.get("recommendation"), due_at=utc(due_at(inspection.submitted_at, severity)),
            resolved_at=utc(resolved.resolved_at) if resolved else None,
        ))
    items.sort(key=lambda item: (item.resolved_at is not None, item.due_at))
    return CarePlanView(reminders=plan.reminders if plan else True, items=items)


async def set_reminders(db: AsyncSession, inspection: Inspection, reminders: bool) -> None:
    statement = insert(InspectionCarePlan).values(inspection_id=inspection.id, reminders=reminders, updated_at=now())
    await db.execute(statement.on_conflict_do_update(
        index_elements=[InspectionCarePlan.inspection_id],
        set_={"reminders": reminders, "updated_at": statement.excluded.updated_at},
    ))


async def resolve_finding(db: AsyncSession, inspection: Inspection, key: str, resolved: bool) -> None:
    template = await db.get(InspectionTemplate, inspection.template_id)
    if key not in {field["key"] for field, _ in failed_checks(template.fields, inspection.answers)}:
        raise HTTPException(404, detail={"code": "FINDING_NOT_FOUND"})
    row = await db.get(InspectionFindingProgress, (inspection.id, key))
    if resolved:
        if row is None:
            db.add(InspectionFindingProgress(inspection_id=inspection.id, field_key=key, resolved_at=now()))
        elif row.resolved_at is None:
            row.resolved_at = now()
    elif row is not None:
        if row.reminded_at is None:
            await db.delete(row)
        else:
            row.resolved_at = None
    await db.flush()


def share_view(share: InspectionReportShare) -> ReportShareView:
    return ReportShareView(
        id=share.id, audience=share.audience, include_photos=share.include_photos, show_vin=share.show_vin,
        created_at=utc(share.created_at), expires_at=utc(share.expires_at), revoked_at=utc(share.revoked_at),
        view_count=share.view_count, last_viewed_at=utc(share.last_viewed_at),
    )


def share_code(report: InspectionReport) -> str:
    return report.sha256[:8].upper()


def token_hash(token: str) -> str:
    return sha256(token.encode()).hexdigest()


async def create_share(db: AsyncSession, inspection: Inspection, actor_id: UUID,
                       data: ReportShareInput) -> CreatedReportShare:
    report = await get_latest_report(db, inspection.id)
    if report is None or report.status != "ready":
        raise HTTPException(409, detail={"code": "INSPECTION_REPORT_PENDING"})
    timestamp = now()
    active = await db.scalar(select(func.count(InspectionReportShare.id)).where(
        InspectionReportShare.inspection_id == inspection.id, InspectionReportShare.revoked_at.is_(None),
        InspectionReportShare.expires_at > timestamp,
    ))
    if active >= MAX_ACTIVE_SHARES:
        raise HTTPException(409, detail={"code": "REPORT_SHARE_LIMIT"})
    token = token_urlsafe(24)
    share = InspectionReportShare(
        inspection_id=inspection.id, report_id=report.id, created_by=actor_id, token_hash=token_hash(token),
        audience=data.audience, include_photos=data.include_photos, show_vin=data.show_vin,
        created_at=timestamp, expires_at=timestamp + timedelta(days=data.expires_in_days), view_count=0,
    )
    db.add(share)
    await db.flush()
    audit(db, "inspection_report_shared", actor_id, share.id)
    return CreatedReportShare(share=share_view(share), token=token, code=share_code(report))


async def list_shares(db: AsyncSession, inspection: Inspection) -> list[ReportShareView]:
    shares = await db.scalars(select(InspectionReportShare).where(
        InspectionReportShare.inspection_id == inspection.id,
    ).order_by(InspectionReportShare.created_at.desc(), InspectionReportShare.id.desc()).limit(MAX_ACTIVE_SHARES))
    return [share_view(share) for share in shares]


async def revoke_share(db: AsyncSession, inspection: Inspection, share_id: UUID, actor_id: UUID) -> None:
    share = await db.scalar(select(InspectionReportShare).where(
        InspectionReportShare.id == share_id, InspectionReportShare.inspection_id == inspection.id,
    ).with_for_update())
    if share is None:
        raise HTTPException(404, detail={"code": "REPORT_SHARE_NOT_FOUND"})
    if share.revoked_at is None:
        share.revoked_at = now()
        audit(db, "inspection_report_share_revoked", actor_id, share.id)


async def public_report(db: AsyncSession, token: str) -> PublicReportView:
    share = await db.scalar(select(InspectionReportShare).where(
        InspectionReportShare.token_hash == token_hash(token),
    ).with_for_update()) if TOKEN_PATTERN.fullmatch(token) else None
    if share is None:
        # Imported here: the Wallet cards build on the care plan.
        from app.modules.wallet.services.cards import scanned_report

        scanned = await scanned_report(db, token)
        if scanned is None:
            raise HTTPException(404, detail={"code": "REPORT_SHARE_NOT_FOUND"})
        return await report_view(db, *scanned, audience="buyer", include_photos=True, show_vin=False, expires_at=None)
    timestamp = now()
    if share.revoked_at is not None:
        raise HTTPException(410, detail={"code": "REPORT_SHARE_REVOKED"})
    if share.expires_at <= timestamp:
        raise HTTPException(410, detail={"code": "REPORT_SHARE_EXPIRED"})
    inspection = await db.get(Inspection, share.inspection_id)
    report = await db.get(InspectionReport, share.report_id)
    view = await report_view(db, inspection, report, audience=share.audience, include_photos=share.include_photos,
                             show_vin=share.show_vin, expires_at=share.expires_at)
    share.view_count += 1
    share.last_viewed_at = timestamp
    return view


async def report_view(db: AsyncSession, inspection: Inspection, report: InspectionReport, *, audience: str,
                      include_photos: bool, show_vin: bool, expires_at: datetime | None) -> PublicReportView:
    template = await db.get(InspectionTemplate, inspection.template_id)
    booking, block = (await db.execute(select(Booking, CalendarBlock).join(
        CalendarBlock, CalendarBlock.id == Booking.calendar_block_id,
    ).where(Booking.id == inspection.booking_id))).one()
    vehicle = await db.scalar(select(CheckoutQuote.details["vehicle_description"].as_string()).join(
        Checkout, Checkout.id == CheckoutQuote.id,
    ).where(Checkout.request_id == booking.request_id))
    reviews, rating = (await db.execute(select(func.count(), func.avg(InspectionRating.stars)).where(
        InspectionRating.evaluator_id == block.evaluator_id))).one()
    results = [inspection.answers.get(field["key"], {}).get("value") for field in template.fields if field["kind"] == "check"]
    evidence = list(await db.scalars(select(Evidence).where(
        Evidence.inspection_id == inspection.id, Evidence.status == "verified",
    ).order_by(Evidence.verified_at, Evidence.id).limit(MAX_EVIDENCE)))
    photos = []
    if include_photos:
        try:
            ttl = get_settings().storage_url_ttl_seconds
            photos = [PublicPhoto(url=storage.download_url(photo_key(item), f"foto-{index}.jpg", ttl),
                                  caption=item.caption) for index, item in enumerate(evidence, 1)]
        except storage.StorageUnavailable:
            raise unavailable_storage() from None
    vin = inspection.vin
    return PublicReportView(
        code=share_code(report), sha256=report.sha256, sealed_at=utc(report.ready_at), expires_at=utc(expires_at),
        audience=audience, vehicle=vehicle, vehicle_class=inspection.vehicle_class_name,
        service_name=inspection.service_name, vin=vin if show_vin or not vin else "•••• " + vin[-4:],
        odometer_km=inspection.odometer_km, evaluator_name=booking.evaluator_name,
        evaluator_rating=round(float(rating), 1) if rating is not None else None, evaluator_reviews=reviews,
        passed=results.count("pass"), failed=results.count("fail"), not_applicable=results.count("not_applicable"),
        findings=[PublicFinding(label=field["label"], severity=answer.get("severity"), note=answer.get("note"),
                                recommendation=answer.get("recommendation"))
                  for field, answer in failed_checks(template.fields, inspection.answers)],
        photo_count=len(evidence), photos=photos,
    )


async def send_care_reminders(db: AsyncSession) -> bool:
    """Queue one push per unresolved finding when its reminder date arrives."""
    global _next_scan
    timestamp = now()
    if _next_scan is not None and timestamp < _next_scan:
        return False
    _next_scan = timestamp + SCAN_INTERVAL
    muted = select(InspectionCarePlan.inspection_id).where(
        InspectionCarePlan.inspection_id == Inspection.id, InspectionCarePlan.reminders.is_(False)).exists()
    rows = (await db.execute(
        request_records().with_only_columns(Inspection, Quote.customer_id)
        .join(Inspection, Inspection.booking_id == Booking.id)
        .where(Inspection.status == "submitted", Inspection.submitted_at >= timestamp - REMINDER_WINDOW,
               InspectionRequest.status == "confirmed", ~muted)
    )).all()
    templates: dict[UUID, InspectionTemplate] = {}
    for inspection, customer_id in rows:
        template = templates.get(inspection.template_id) or await db.get(InspectionTemplate, inspection.template_id)
        templates[inspection.template_id] = template
        findings = failed_checks(template.fields, inspection.answers)
        if not findings:
            continue
        progress = {row.field_key: row for row in await db.scalars(select(InspectionFindingProgress).where(
            InspectionFindingProgress.inspection_id == inspection.id))}
        for field, answer in findings:
            row = progress.get(field["key"])
            severity = answer.get("severity")
            due = due_at(inspection.submitted_at, severity)
            if row is not None and (row.resolved_at or row.reminded_at):
                continue
            if not remind_at(inspection.submitted_at, severity) <= timestamp < due:
                continue
            await enqueue_push(db, {customer_id}, "care_reminder", inspection.booking_id,
                               event_id=uuid5(NAMESPACE_URL, f"care:{inspection.id}:{field['key']}"), expires_at=due)
            statement = insert(InspectionFindingProgress).values(
                inspection_id=inspection.id, field_key=field["key"], reminded_at=timestamp)
            await db.execute(statement.on_conflict_do_update(
                index_elements=[InspectionFindingProgress.inspection_id, InspectionFindingProgress.field_key],
                set_={"reminded_at": timestamp}, where=and_(InspectionFindingProgress.reminded_at.is_(None)),
            ))
    return False


async def customer_care_overview(db: AsyncSession, customer_id: UUID) -> dict:
    """Pending repairs per recent report and the reminders already sent, for the home snapshot."""
    timestamp = now()
    reservation_checkout = aliased(Checkout)
    rows = (await db.execute(
        request_records().with_only_columns(
            Inspection, InspectionCarePlan.reminders,
            CheckoutQuote.details["vehicle_description"].as_string().label("vehicle_description"),
        ).join(Inspection, Inspection.booking_id == Booking.id)
        .outerjoin(InspectionCarePlan, InspectionCarePlan.inspection_id == Inspection.id)
        .outerjoin(reservation_checkout, reservation_checkout.request_id == Booking.request_id)
        .outerjoin(CheckoutQuote, CheckoutQuote.id == reservation_checkout.id)
        .where(Quote.customer_id == customer_id, Inspection.status == "submitted",
               Inspection.submitted_at >= timestamp - REMINDER_WINDOW, InspectionRequest.status == "confirmed",
               ~awaiting_customer_confirmation(InspectionRequest.id))
        .order_by(Inspection.submitted_at.desc()).limit(10)
    )).all()
    pending, reminders = [], []
    templates: dict[UUID, InspectionTemplate] = {}
    for inspection, enabled, vehicle in rows:
        template = templates.get(inspection.template_id) or await db.get(InspectionTemplate, inspection.template_id)
        templates[inspection.template_id] = template
        findings = failed_checks(template.fields, inspection.answers)
        if not findings:
            continue
        progress = {row.field_key: row for row in await db.scalars(select(InspectionFindingProgress).where(
            InspectionFindingProgress.inspection_id == inspection.id))}
        open_items = []
        for field, answer in findings:
            row = progress.get(field["key"])
            if row is not None and row.resolved_at:
                continue
            due = due_at(inspection.submitted_at, answer.get("severity"))
            open_items.append(due)
            if enabled is not False and row is not None and row.reminded_at:
                reminders.append({"booking_id": inspection.booking_id, "label": field["label"],
                                  "due_at": utc(due), "reminded_at": utc(row.reminded_at)})
        if open_items:
            pending.append({"booking_id": inspection.booking_id, "vehicle_description": vehicle,
                            "pending": len(open_items), "next_due_at": utc(min(open_items))})
    reminders.sort(key=lambda item: item["reminded_at"], reverse=True)
    return {"care_pending": pending, "care_reminders": reminders[:20]}
