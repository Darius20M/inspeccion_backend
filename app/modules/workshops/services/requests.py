"""The customer's side of a repair: ask for prices, compare, book a day and rate it."""
from base64 import b64encode
from calendar import monthrange
from datetime import date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import now
from app.modules.auth.repositories.authentication import audit
from app.modules.eligibility.schemas.coverage import Coordinates
from app.modules.inspections.models.inspection import Inspection
from app.modules.inspections.services.care import resolve_finding
from app.modules.storage.services.profile_photo import sanitize_image
from app.modules.workshops.models.workshop import (
    Workshop,
    WorkshopMessage,
    WorkshopMessagePhoto,
    WorkshopQuote,
    WorkshopRequest,
)
from app.modules.workshops.schemas.workshop import (
    FinishInput,
    MessageInput,
    MessageView,
    QuoteView,
    RequestInput,
    RequestView,
    VisitDay,
    VisitInput,
    VisitView,
)
from app.modules.workshops.services.directory import cards, day_windows, not_found, pending_findings, visit_place

ACTIVE = ("open", "booked")
VISIT_DAYS = 5
SEARCH_DAYS = 21
VISITS_PER_DAY = 6
MESSAGE_LIMIT = 100


def conflict(code: str) -> HTTPException:
    return HTTPException(409, detail={"code": code})


async def own_request(db: AsyncSession, request_id: UUID, customer_id: UUID, *, lock: bool = False) -> WorkshopRequest:
    query = select(WorkshopRequest).where(WorkshopRequest.id == request_id, WorkshopRequest.customer_id == customer_id)
    row = await db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise HTTPException(404, detail={"code": "WORKSHOP_REQUEST_NOT_FOUND"})
    return row


async def own_quote(db: AsyncSession, quote_id: UUID, customer_id: UUID) -> tuple[WorkshopQuote, WorkshopRequest]:
    row = (await db.execute(select(WorkshopQuote, WorkshopRequest).join(
        WorkshopRequest, WorkshopRequest.id == WorkshopQuote.request_id,
    ).where(WorkshopQuote.id == quote_id, WorkshopRequest.customer_id == customer_id))).tuples().one_or_none()
    if row is None:
        raise HTTPException(404, detail={"code": "WORKSHOP_QUOTE_NOT_FOUND"})
    return row


async def create_request(db: AsyncSession, inspection: Inspection, customer_id: UUID, data: RequestInput) -> WorkshopRequest:
    """The caller holds the inspection row, so two taps cannot ask twice for the same repair."""
    if not get_settings().workshop_quotes_enabled:
        raise conflict("WORKSHOP_QUOTES_PAUSED")
    pending = {item.key: item for item in await pending_findings(db, inspection)}
    if set(data.findings) - set(pending):
        raise conflict("WORKSHOP_FINDING_RESOLVED")
    active = await db.scalars(select(WorkshopRequest).where(
        WorkshopRequest.inspection_id == inspection.id, WorkshopRequest.status.in_(ACTIVE)))
    if any(item["key"] in data.findings for row in active for item in row.findings):
        raise conflict("WORKSHOP_REQUEST_ACTIVE")
    workshops = list(await db.scalars(select(Workshop).where(
        Workshop.id.in_(data.workshop_ids), Workshop.active.is_(True))))
    if len(workshops) != len(data.workshop_ids):
        raise not_found()
    if any(not set(data.findings) & set(item.repairs) for item in workshops):
        raise conflict("WORKSHOP_DOES_NOT_REPAIR")
    place, vehicle = await visit_place(db, inspection)
    row = WorkshopRequest(
        inspection_id=inspection.id, customer_id=customer_id, status="open", timing=data.timing, note=data.note or None,
        findings=[pending[key].model_dump(mode="json") for key in data.findings], vehicle=vehicle,
        latitude=place.latitude, longitude=place.longitude, created_at=now(),
    )
    db.add(row)
    await db.flush()
    db.add_all(WorkshopQuote(request_id=row.id, workshop_id=key, status="sent") for key in data.workshop_ids)
    audit(db, "workshop_request_sent", customer_id, row.id)
    await db.flush()
    return row


def add_months(day: date, months: int) -> date:
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return date(year, month + 1, min(day.day, monthrange(year, month + 1)[1]))


def visit_view(request: WorkshopRequest, quote: WorkshopQuote, workshop: Workshop) -> VisitView | None:
    if request.visit_at is None or request.status not in ("booked", "done"):
        return None
    delivered = request.ready_at or request.finished_at or max(request.visit_at, now())
    booked = request.status == "booked"
    return VisitView(
        quote_id=quote.id, address=workshop.address, city=workshop.city, sector=workshop.sector, phone=workshop.phone,
        timezone=workshop.timezone, starts_at=request.visit_at, booked_at=request.booked_at, repairing_at=request.repairing_at,
        ready_at=request.ready_at, finished_at=request.finished_at,
        warranty_until=add_months(delivered.astimezone(ZoneInfo(workshop.timezone)).date(), quote.warranty_months)
        if quote.warranty_months else None,
        can_change=booked and request.repairing_at is None and request.ready_at is None and request.visit_at > now(),
        can_finish=booked and (request.ready_at is not None or request.visit_at <= now()),
        stars=request.stars, comment=request.comment,
    )


def expired(quote: WorkshopQuote, workshop: Workshop) -> bool:
    return quote.valid_until is not None and quote.valid_until < now().astimezone(ZoneInfo(workshop.timezone)).date()


async def request_view(db: AsyncSession, request: WorkshopRequest) -> RequestView:
    rows = (await db.execute(select(WorkshopQuote, Workshop).join(Workshop, Workshop.id == WorkshopQuote.workshop_id).where(
        WorkshopQuote.request_id == request.id))).tuples().all()
    messages = dict((await db.execute(select(WorkshopMessage.quote_id, func.count()).where(
        WorkshopMessage.quote_id.in_([quote.id for quote, _ in rows])).group_by(WorkshopMessage.quote_id))).tuples().all())
    near = await cards(db, [workshop for _, workshop in rows], Coordinates(latitude=request.latitude, longitude=request.longitude))
    order = {"quoted": 0, "seen": 1, "sent": 2, "declined": 3}
    quotes = [QuoteView(
        id=quote.id, workshop=near[workshop.id], status=quote.status, seen_at=quote.seen_at, answered_at=quote.answered_at,
        currency=workshop.currency, lines=quote.lines, total_minor=quote.total_minor, original_parts=quote.original_parts,
        work_days=quote.work_days, pickup=quote.pickup, warranty_months=quote.warranty_months, message=quote.message,
        valid_until=quote.valid_until, expired=expired(quote, workshop), messages=messages.get(quote.id, 0),
    ) for quote, workshop in rows]
    quotes.sort(key=lambda item: (order[item.status], item.total_minor or 0, item.workshop.distance_meters))
    chosen = next(((quote, workshop) for quote, workshop in rows if quote.id == request.quote_id), None)
    return RequestView(
        id=request.id, booking_id=await db.scalar(select(Inspection.booking_id).where(Inspection.id == request.inspection_id)),
        inspection_id=request.inspection_id, vehicle=request.vehicle, status=request.status, timing=request.timing,
        note=request.note, created_at=request.created_at, findings=request.findings, quotes=quotes,
        visit=visit_view(request, *chosen) if chosen else None,
    )


async def cancel_request(db: AsyncSession, request: WorkshopRequest, customer_id: UUID) -> None:
    if request.status == "cancelled":
        return
    if request.status != "open":
        raise conflict("WORKSHOP_REQUEST_CLOSED")
    request.status = "cancelled"
    audit(db, "workshop_request_cancelled", customer_id, request.id)


async def bookable(db: AsyncSession, request: WorkshopRequest, quote_id: UUID) -> tuple[WorkshopQuote, Workshop]:
    row = (await db.execute(select(WorkshopQuote, Workshop).join(Workshop, Workshop.id == WorkshopQuote.workshop_id).where(
        WorkshopQuote.id == quote_id, WorkshopQuote.request_id == request.id))).tuples().one_or_none()
    if row is None:
        raise HTTPException(404, detail={"code": "WORKSHOP_QUOTE_NOT_FOUND"})
    if request.status not in ACTIVE or (request.status == "booked" and request.quote_id != quote_id):
        raise conflict("WORKSHOP_REQUEST_CLOSED")
    if request.status == "booked" and (request.repairing_at or request.ready_at or request.visit_at <= now()):
        raise conflict("WORKSHOP_VISIT_STARTED")
    quote, workshop = row
    if quote.status != "quoted" or (request.status == "open" and (expired(quote, workshop) or not workshop.active)):
        raise conflict("WORKSHOP_QUOTE_EXPIRED")
    return row


def visit_days(workshop: Workshop) -> list[VisitDay]:
    """Open days from tomorrow. The vehicle arrives with at least an hour left before closing."""
    zone = ZoneInfo(workshop.timezone)
    today = now().astimezone(zone).date()
    days = []
    for offset in range(1, SEARCH_DAYS + 1):
        day = today + timedelta(days=offset)
        times = [datetime.combine(day, time(minute // 60, minute % 60), zone)
                 for window in day_windows(workshop, day)
                 for minute in range(window.start_minute, window.end_minute - 59, 60)]
        if times:
            days.append(VisitDay(day=day, times=times[:VISITS_PER_DAY]))
        if len(days) == VISIT_DAYS:
            break
    return days


async def book_visit(db: AsyncSession, request: WorkshopRequest, customer_id: UUID, data: VisitInput) -> None:
    quote, workshop = await bookable(db, request, data.quote_id)
    if not any(data.starts_at == moment for day in visit_days(workshop) for moment in day.times):
        raise conflict("WORKSHOP_TIME_UNAVAILABLE")
    moved = request.status == "booked"
    request.status, request.quote_id, request.visit_at = "booked", quote.id, data.starts_at
    if not moved:
        request.booked_at = now()
    audit(db, "workshop_visit_moved" if moved else "workshop_visit_booked", customer_id, request.id)


async def cancel_visit(db: AsyncSession, request: WorkshopRequest, customer_id: UUID) -> None:
    """The quotes stay: the customer can choose another workshop."""
    if request.status != "booked":
        raise conflict("WORKSHOP_REQUEST_CLOSED")
    if request.repairing_at or request.ready_at or request.visit_at <= now():
        raise conflict("WORKSHOP_VISIT_STARTED")
    request.status, request.quote_id, request.visit_at, request.booked_at = "open", None, None, None
    audit(db, "workshop_visit_cancelled", customer_id, request.id)


async def finish(db: AsyncSession, request: WorkshopRequest, customer_id: UUID, data: FinishInput) -> None:
    if request.status != "booked":
        raise conflict("WORKSHOP_REQUEST_CLOSED")
    if request.ready_at is None and request.visit_at > now():
        raise conflict("WORKSHOP_VISIT_PENDING")
    request.status, request.finished_at, request.stars = "done", now(), data.stars
    request.comment = data.comment or None
    inspection = await db.get_one(Inspection, request.inspection_id)
    for finding in request.findings:
        await resolve_finding(db, inspection, finding["key"], True)
    audit(db, "workshop_repair_rated", customer_id, request.id)


async def message_views(db: AsyncSession, quote: WorkshopQuote, rows: list[WorkshopMessage]) -> list[MessageView]:
    photos = set(await db.scalars(select(WorkshopMessagePhoto.message_id).where(
        WorkshopMessagePhoto.message_id.in_([row.id for row in rows]))))

    def read(row: WorkshopMessage) -> bool:
        until = quote.workshop_read_at if row.from_customer else quote.customer_read_at
        return until is not None and row.created_at <= until

    return [MessageView(id=row.id, from_customer=row.from_customer, body=row.body, created_at=row.created_at,
                        read=read(row), has_photo=row.id in photos) for row in rows]


async def messages(db: AsyncSession, quote: WorkshopQuote) -> list[MessageView]:
    rows = list(await db.scalars(select(WorkshopMessage).where(WorkshopMessage.quote_id == quote.id).order_by(
        WorkshopMessage.created_at.desc(), WorkshopMessage.id).limit(MESSAGE_LIMIT)))
    return await message_views(db, quote, rows[::-1])


async def message_photo(db: AsyncSession, quote_id: UUID, message_id: UUID) -> dict[str, str]:
    data = await db.scalar(select(WorkshopMessagePhoto.data).join(
        WorkshopMessage, WorkshopMessage.id == WorkshopMessagePhoto.message_id).where(
        WorkshopMessage.id == message_id, WorkshopMessage.quote_id == quote_id))
    if data is None:
        raise HTTPException(404, detail={"code": "MESSAGE_PHOTO_NOT_FOUND"})
    return {"photo": b64encode(data).decode("ascii")}


async def write_message(db: AsyncSession, quote: WorkshopQuote, request: WorkshopRequest, data: MessageInput, *,
                        from_customer: bool) -> WorkshopMessage:
    # After the repair the chosen workshop stays reachable: that is how the customer claims the warranty.
    if request.status == "cancelled" or (request.status != "open" and request.quote_id != quote.id):
        raise conflict("WORKSHOP_REQUEST_CLOSED")
    picture = await run_in_threadpool(sanitize_image, data.photo, "MESSAGE_PHOTO_INVALID", size=1400) if data.photo else None
    row = WorkshopMessage(quote_id=quote.id, from_customer=from_customer, body=data.body or "Foto", created_at=now())
    db.add(row)
    await db.flush()
    if picture:
        db.add(WorkshopMessagePhoto(message_id=row.id, data=picture))
        await db.flush()
    return row


async def plan_requests(db: AsyncSession, inspection_id: UUID) -> dict[str, dict]:
    """What the care plan shows next to each finding: its latest request and how many prices it has."""
    rows = (await db.execute(
        select(WorkshopRequest, func.count(WorkshopQuote.id).filter(WorkshopQuote.status == "quoted"))
        .join(WorkshopQuote, WorkshopQuote.request_id == WorkshopRequest.id)
        .where(WorkshopRequest.inspection_id == inspection_id, WorkshopRequest.status != "cancelled")
        .group_by(WorkshopRequest.id).order_by(WorkshopRequest.created_at))).tuples().all()
    return {finding["key"]: {"id": request.id, "status": request.status, "quotes": count,
                             "can_finish": request.status == "booked"
                             and (request.ready_at is not None or request.visit_at <= now())}
            for request, count in rows for finding in request.findings}


async def close_resolved(db: AsyncSession, inspection: Inspection, customer_id: UUID) -> None:
    """Nobody should keep pricing something the customer already repaired."""
    pending = {item.key for item in await pending_findings(db, inspection)}
    for request in await db.scalars(select(WorkshopRequest).where(
        WorkshopRequest.inspection_id == inspection.id, WorkshopRequest.status == "open").with_for_update()):
        if not any(item["key"] in pending for item in request.findings):
            await cancel_request(db, request, customer_id)
