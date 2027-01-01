"""What a workshop does with its data and quotes, and what the platform sees of it.

Only `set_active` and the views are open to administrators; the rest waits for the workshops' own accounts.
"""
from datetime import timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.config import get_settings
from app.core.security import now
from app.integrations.storage import client as storage
from app.modules.auth.repositories.authentication import audit
from app.modules.eligibility.schemas.coverage import Coordinates
from app.modules.notifications.services.push import enqueue_push
from app.modules.storage.models.evidence import Evidence
from app.modules.storage.services.evidence import photo_key
from app.modules.storage.services.profile_photo import sanitize_image
from app.modules.users.models.user import User
from app.modules.workshops.models.workshop import (
    Workshop,
    WorkshopImage,
    WorkshopMessage,
    WorkshopQuote,
    WorkshopRequest,
    WorkshopWatch,
)
from app.modules.workshops.schemas.workshop import (
    AdminQuoteView,
    AnswerInput,
    AnswerView,
    ImageLink,
    WorkshopAdminView,
    WorkshopImageInput,
    WorkshopImageView,
    WorkshopInput,
)
from app.modules.workshops.services.directory import RADIUS_METERS, image_url, meters_between, not_found
from app.modules.workshops.services.requests import ACTIVE, conflict, messages

MAX_PHOTOS = 8
SIZES = {"logo": 512, "cover": 1600, "photo": 1400}


async def admin_view(db: AsyncSession, workshop: Workshop) -> WorkshopAdminView:
    images = await db.execute(select(WorkshopImage.id, WorkshopImage.kind).where(WorkshopImage.workshop_id == workshop.id).order_by(
        WorkshopImage.created_at, WorkshopImage.id))
    values = {name: getattr(workshop, name) for name in WorkshopInput.model_fields}
    return WorkshopAdminView(id=workshop.id, images=[WorkshopImageView(id=key, url=image_url(key), kind=kind) for key, kind in images], **values)


async def notify_watchers(db: AsyncSession, workshop: Workshop) -> None:
    place = Coordinates(latitude=workshop.latitude, longitude=workshop.longitude)
    for watch in list(await db.scalars(select(WorkshopWatch).with_for_update())):
        if meters_between(place, Coordinates(latitude=watch.latitude, longitude=watch.longitude)) <= RADIUS_METERS:
            await enqueue_push(db, {watch.user_id}, "workshop_nearby", watch.booking_id, event_id=workshop.id)
            await db.delete(watch)


async def save_workshop(db: AsyncSession, actor_id: UUID, data: WorkshopInput, workshop_id: UUID | None = None) -> Workshop:
    workshop = await db.get(Workshop, workshop_id, with_for_update=True) if workshop_id else Workshop(created_at=now())
    if workshop is None:
        raise not_found()
    published = bool(workshop_id and workshop.active)
    for name, value in data.model_dump().items():
        setattr(workshop, name, [day.isoformat() for day in value] if name == "closed_on" else value)
    db.add(workshop)
    try:
        async with db.begin_nested():
            await db.flush()
    except IntegrityError:
        raise conflict("WORKSHOP_ALREADY_EXISTS") from None
    audit(db, "workshop_updated" if workshop_id else "workshop_created", actor_id, workshop.id)
    if workshop.active and not published:
        await notify_watchers(db, workshop)
    return workshop


async def set_active(db: AsyncSession, actor_id: UUID, workshop_id: UUID, active: bool, reason: str | None) -> Workshop:
    workshop = await db.get(Workshop, workshop_id, with_for_update=True)
    if workshop is None:
        raise not_found()
    if workshop.active != active:
        workshop.active = active
        await db.flush()
        audit(db, "workshop_shown" if active else "workshop_hidden", actor_id, workshop.id, reason)
        if active:
            await notify_watchers(db, workshop)
    return workshop


async def add_image(db: AsyncSession, workshop_id: UUID, actor_id: UUID, data: WorkshopImageInput) -> ImageLink:
    picture = await run_in_threadpool(sanitize_image, data.data, "WORKSHOP_IMAGE_INVALID", size=SIZES[data.kind])
    if await db.get(Workshop, workshop_id, with_for_update=True) is None:
        raise not_found()
    same = select(WorkshopImage).where(WorkshopImage.workshop_id == workshop_id, WorkshopImage.kind == data.kind)
    if data.kind != "photo":
        for previous in await db.scalars(same):
            await db.delete(previous)
    elif await db.scalar(select(func.count()).select_from(same.subquery())) >= MAX_PHOTOS:
        raise conflict("WORKSHOP_PHOTO_LIMIT")
    image = WorkshopImage(workshop_id=workshop_id, kind=data.kind, data=picture, created_at=now())
    db.add(image)
    await db.flush()
    audit(db, "workshop_image_added", actor_id, image.id)
    return ImageLink(id=image.id, url=image_url(image.id))


async def remove_image(db: AsyncSession, workshop_id: UUID, actor_id: UUID, image_id: UUID) -> None:
    image = await db.get(WorkshopImage, image_id)
    if image is not None and image.workshop_id == workshop_id:
        await db.delete(image)
        audit(db, "workshop_image_removed", actor_id, image_id)


def quote_rows():
    return select(WorkshopQuote, WorkshopRequest, Workshop, User).join(
        WorkshopRequest, WorkshopRequest.id == WorkshopQuote.request_id,
    ).join(Workshop, Workshop.id == WorkshopQuote.workshop_id).join(User, User.id == WorkshopRequest.customer_id)


async def photo_urls(db: AsyncSession, request: WorkshopRequest) -> list[str]:
    """The evaluator's pictures of these findings, when the storage can sign them."""
    wanted = [UUID(photo) for finding in request.findings for photo in finding["photos"]]
    rows = await db.scalars(select(Evidence).where(
        Evidence.id.in_(wanted), Evidence.inspection_id == request.inspection_id, Evidence.status == "verified"))
    ttl = get_settings().storage_url_ttl_seconds
    try:
        return [storage.download_url(photo_key(row), f"foto-{row.id}.jpg", ttl) for row in rows]
    except storage.StorageUnavailable:
        return []


async def quote_view(db: AsyncSession, quote: WorkshopQuote, request: WorkshopRequest, workshop: Workshop,
                     customer: User) -> AdminQuoteView:
    chosen = request.quote_id == quote.id and request.status in ("booked", "done")
    return AdminQuoteView(
        id=quote.id, request_id=request.id, workshop_id=workshop.id, workshop_name=workshop.name, status=quote.status,
        request_status=request.status, vehicle=request.vehicle, timing=request.timing, note=request.note,
        findings=request.findings, photo_urls=await photo_urls(db, request), created_at=request.created_at, currency=workshop.currency, total_minor=quote.total_minor,
        answer=AnswerView.model_validate(quote, from_attributes=True) if quote.status == "quoted" else None, chosen=chosen,
        visit_at=request.visit_at if chosen else None, repairing_at=request.repairing_at if chosen else None,
        ready_at=request.ready_at if chosen else None, customer_name=customer.full_name if chosen else None,
        customer_phone=customer.phone if chosen else None, messages=await messages(db, quote),
    )


async def list_quotes(db: AsyncSession, workshop_id: UUID | None, limit: int, offset: int, *, state: str | None = None,
                      quote_id: UUID | None = None) -> list[AdminQuoteView]:
    query = quote_rows().where(WorkshopRequest.status.in_(ACTIVE) | (
        (WorkshopRequest.status == "done") & (WorkshopRequest.quote_id == WorkshopQuote.id)))
    if workshop_id:
        query = query.where(WorkshopQuote.workshop_id == workshop_id)
    if quote_id:
        query = query.where(WorkshopQuote.id == quote_id)
    if state == "booked":
        query = query.where(WorkshopRequest.status.in_(("booked", "done")), WorkshopRequest.quote_id == WorkshopQuote.id)
    elif state:
        waiting = WorkshopQuote.status.in_(("sent", "seen"))
        query = query.where(WorkshopRequest.status == "open", waiting if state == "waiting" else ~waiting)
    rows = (await db.execute(query.order_by(WorkshopRequest.created_at.desc(), WorkshopQuote.id)
                             .offset(offset).limit(limit))).tuples().all()
    return [await quote_view(db, *row) for row in rows]


async def locked_quote(db: AsyncSession, quote_id: UUID) -> tuple[WorkshopQuote, WorkshopRequest, Workshop, User]:
    request_id = await db.scalar(select(WorkshopQuote.request_id).where(WorkshopQuote.id == quote_id))
    # Same order as the customer's actions: the request first.
    await db.scalar(select(WorkshopRequest.id).where(WorkshopRequest.id == request_id).with_for_update())
    row = (await db.execute(quote_rows().where(WorkshopQuote.id == quote_id).execution_options(
        populate_existing=True))).tuples().one_or_none()
    if row is None:
        raise HTTPException(404, detail={"code": "WORKSHOP_QUOTE_NOT_FOUND"})
    return row


async def mark_seen(db: AsyncSession, quote_id: UUID) -> AdminQuoteView:
    row = await locked_quote(db, quote_id)
    if row[0].status == "sent":
        row[0].status, row[0].seen_at = "seen", now()
    return await quote_view(db, *row)


async def mark_messages_read(db: AsyncSession, quote_id: UUID, message_id: UUID) -> None:
    quote, *_ = await locked_quote(db, quote_id)
    until = await db.scalar(select(WorkshopMessage.created_at).where(
        WorkshopMessage.id == message_id, WorkshopMessage.quote_id == quote_id))
    if until and (quote.workshop_read_at is None or quote.workshop_read_at < until):
        quote.workshop_read_at = until


async def answer(db: AsyncSession, quote_id: UUID, actor_id: UUID, data: AnswerInput) -> AdminQuoteView:
    row = await locked_quote(db, quote_id)
    quote, request, workshop, _ = row
    # Once the customer books, the price they accepted cannot move.
    if request.status != "open":
        raise conflict("WORKSHOP_REQUEST_CLOSED")
    first = quote.status != "quoted"
    timestamp = now()
    quote.seen_at = quote.seen_at or timestamp
    quote.answered_at = timestamp if first or quote.answered_at is None else quote.answered_at
    if data.decline:
        quote.status = "declined"
        quote.lines = quote.total_minor = quote.valid_until = None
    else:
        quote.status = "quoted"
        quote.lines = [line.model_dump() for line in data.lines]
        quote.total_minor = sum(line.amount_minor for line in data.lines)
        quote.original_parts, quote.work_days, quote.pickup = data.original_parts, data.work_days, data.pickup
        quote.warranty_months, quote.message = data.warranty_months, data.message or None
        quote.valid_until = (timestamp + timedelta(days=data.valid_days)).astimezone(ZoneInfo(workshop.timezone)).date()
        if first:
            await enqueue_push(db, {request.customer_id}, "workshop_quote", request.id, event_id=quote.id)
    audit(db, "workshop_quote_answered", actor_id, quote.id)
    return await quote_view(db, *row)


async def advance(db: AsyncSession, quote_id: UUID, actor_id: UUID, step: str) -> AdminQuoteView:
    row = await locked_quote(db, quote_id)
    quote, request, _, _ = row
    if request.status != "booked" or request.quote_id != quote.id:
        raise conflict("WORKSHOP_REQUEST_CLOSED")
    request.repairing_at = request.repairing_at or now()
    if step == "ready" and request.ready_at is None:
        request.ready_at = now()
        await enqueue_push(db, {request.customer_id}, "workshop_ready", request.id)
    audit(db, f"workshop_visit_{step}", actor_id, request.id)
    return await quote_view(db, *row)
