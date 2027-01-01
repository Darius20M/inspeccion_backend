"""Workshops near the vehicle and the public page of each one."""
from datetime import date, datetime, timedelta
from math import ceil
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.core.config import get_settings
from app.core.security import now
from app.modules.availability.schemas.availability import HoursWindow
from app.modules.bookings.models.booking import Booking
from app.modules.checkout.models.checkout import Checkout, CheckoutQuote
from app.modules.eligibility.schemas.coverage import Coordinates
from app.modules.inspections.models.inspection import Inspection, InspectionTemplate
from app.modules.inspections.models.care import InspectionFindingProgress
from app.modules.inspections.services.care import failed_checks
from app.modules.pricing.models.rate import Quote
from app.modules.pricing.services.quote import great_circle_meters
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.users.models.user import User
from app.modules.workshops.models.workshop import (
    Workshop,
    WorkshopImage,
    WorkshopQuote,
    WorkshopRequest,
    WorkshopWatch,
)
from app.modules.workshops.schemas.workshop import (
    Finding,
    ImageLink,
    PendingFinding,
    RepairMatch,
    WorkshopCard,
    WorkshopDirectory,
    WorkshopProfile,
    WorkshopReview,
)

RADIUS_METERS = 15_000
MAX_RESULTS = 30
RECENT_REVIEWS = 20


def not_found() -> HTTPException:
    return HTTPException(404, detail={"code": "WORKSHOP_NOT_FOUND"})


def meters_between(a: Coordinates, b: Coordinates) -> float:
    return great_circle_meters((a.latitude, a.longitude), (b.latitude, b.longitude))


def image_url(image_id: UUID) -> str:
    return f"/workshop-images/{image_id}"


async def visit_place(db: AsyncSession, inspection: Inspection) -> tuple[Coordinates, str | None]:
    """Where the inspection happened and the vehicle it was for."""
    quote, vehicle = (await db.execute(
        select(Quote, CheckoutQuote.details["vehicle_description"].as_string())
        .join(InspectionRequest, InspectionRequest.quote_id == Quote.id)
        .join(Booking, Booking.request_id == InspectionRequest.id)
        .outerjoin(Checkout, Checkout.request_id == InspectionRequest.id)
        .outerjoin(CheckoutQuote, CheckoutQuote.id == Checkout.id)
        .where(Booking.id == inspection.booking_id))).one()
    place = quote.center_snapshot or {"latitude": quote.destination_latitude, "longitude": quote.destination_longitude}
    return Coordinates(latitude=float(place["latitude"]), longitude=float(place["longitude"])), vehicle


async def pending_findings(db: AsyncSession, inspection: Inspection) -> list[Finding]:
    template = await db.get_one(InspectionTemplate, inspection.template_id)
    resolved = set(await db.scalars(select(InspectionFindingProgress.field_key).where(
        InspectionFindingProgress.inspection_id == inspection.id, InspectionFindingProgress.resolved_at.is_not(None))))
    return [Finding(key=field["key"], label=field["label"], severity=answer.get("severity"),
                    note=answer.get("note") or answer.get("recommendation"), photos=answer.get("evidence_ids") or [])
            for field, answer in failed_checks(template.fields, inspection.answers) if field["key"] not in resolved]


def day_windows(workshop: Workshop, day: date) -> list[HoursWindow]:
    if day.isoformat() in workshop.closed_on:
        return []
    return [HoursWindow(**window) for window in workshop.hours if window["weekday"] == day.weekday()]


def next_opening(workshop: Workshop, local: datetime) -> HoursWindow | None:
    for offset in range(1, 15):
        if windows := day_windows(workshop, local.date() + timedelta(days=offset)):
            return windows[0]
    return None


async def cards(db: AsyncSession, workshops: list[Workshop], origin: Coordinates) -> dict[UUID, WorkshopCard]:
    ids = [item.id for item in workshops]
    if not ids:
        return {}
    ratings = {row[0]: row[1:] for row in await db.execute(
        select(WorkshopQuote.workshop_id, func.avg(WorkshopRequest.stars), func.count())
        .join(WorkshopRequest, WorkshopRequest.quote_id == WorkshopQuote.id)
        .where(WorkshopQuote.workshop_id.in_(ids), WorkshopRequest.stars.is_not(None))
        .group_by(WorkshopQuote.workshop_id))}
    waits = dict((await db.execute(
        select(WorkshopQuote.workshop_id, func.avg(func.extract("epoch", WorkshopQuote.answered_at - WorkshopRequest.created_at)))
        .join(WorkshopRequest, WorkshopRequest.id == WorkshopQuote.request_id)
        .where(WorkshopQuote.workshop_id.in_(ids), WorkshopQuote.status == "quoted")
        .group_by(WorkshopQuote.workshop_id))).tuples().all())
    logos = dict((await db.execute(select(WorkshopImage.workshop_id, WorkshopImage.id).where(
        WorkshopImage.workshop_id.in_(ids), WorkshopImage.kind == "logo"))).tuples().all())
    result = {}
    for item in workshops:
        local = now().astimezone(ZoneInfo(item.timezone))
        minute = local.hour * 60 + local.minute
        rating, count = ratings.get(item.id, (None, 0))
        today = next((window for window in day_windows(item, local.date()) if window.end_minute > minute), None)
        result[item.id] = WorkshopCard(
            id=item.id, name=item.name, sector=item.sector, address=item.address, city=item.city, timezone=item.timezone,
            logo=image_url(logos[item.id]) if item.id in logos else None,
            latitude=item.latitude, longitude=item.longitude,
            distance_meters=round(meters_between(origin, Coordinates(latitude=item.latitude, longitude=item.longitude))),
            rating=round(float(rating), 1) if rating is not None else None, rating_count=count,
            warranty_months=item.warranty_months, repairs=item.repairs,
            open_now=today is not None and today.start_minute <= minute, today=today,
            opens=next_opening(item, local),
            response_hours=max(1, ceil(float(waits[item.id]) / 3600)) if waits.get(item.id) is not None else None,
        )
    return result


async def directory(db: AsyncSession, inspection: Inspection, customer_id: UUID, near: Coordinates | None) -> WorkshopDirectory:
    place, vehicle = await visit_place(db, inspection)
    origin = near or place
    asked = {finding["key"]: request.id for request in await db.scalars(select(WorkshopRequest).where(
        WorkshopRequest.inspection_id == inspection.id, WorkshopRequest.status.in_(("open", "booked"))))
        for finding in request.findings}
    findings = [PendingFinding(**item.model_dump(), request_id=asked.get(item.key))
                for item in await pending_findings(db, inspection)]
    wanted = {item.key for item in findings}
    # A degree of latitude is about 111 km: a cheap box first, the exact distance afterwards.
    reach = RADIUS_METERS / 111_000
    nearby = [item for item in await db.scalars(select(Workshop).where(
        Workshop.active.is_(True), Workshop.latitude.between(origin.latitude - reach, origin.latitude + reach)))
        if not wanted or wanted & set(item.repairs)]
    found = [card for card in (await cards(db, nearby, origin)).values() if card.distance_meters <= RADIUS_METERS]
    found.sort(key=lambda card: (card.distance_meters, card.name))
    return WorkshopDirectory(
        vehicle=vehicle, latitude=origin.latitude, longitude=origin.longitude, radius_meters=RADIUS_METERS,
        findings=findings, watching=await db.get(WorkshopWatch, customer_id) is not None,
        accepts_quotes=get_settings().workshop_quotes_enabled, workshops=found[:MAX_RESULTS],
    )


def first_name(name: str) -> str:
    """Reviews are public: the surname stays as an initial."""
    first, *rest = name.split()
    return f"{first} {rest[0][0]}." if rest else first


async def profile(db: AsyncSession, workshop_id: UUID, inspection: Inspection, near: Coordinates | None) -> WorkshopProfile:
    workshop = await db.get(Workshop, workshop_id)
    if workshop is None or not workshop.active:
        raise not_found()
    origin = near or (await visit_place(db, inspection))[0]
    card = (await cards(db, [workshop], origin))[workshop.id]
    done = (await db.execute(
        select(WorkshopRequest, User.full_name).join(WorkshopQuote, WorkshopQuote.id == WorkshopRequest.quote_id)
        .join(User, User.id == WorkshopRequest.customer_id)
        .where(WorkshopQuote.workshop_id == workshop.id, WorkshopRequest.status == "done")
        .order_by(WorkshopRequest.finished_at.desc()))).tuples().all()
    images = (await db.execute(select(WorkshopImage.id, WorkshopImage.kind).where(
        WorkshopImage.workshop_id == workshop.id).order_by(WorkshopImage.created_at, WorkshopImage.id))).tuples().all()
    jobs: dict[str, int] = {}
    for request, _ in done:
        for finding in request.findings:
            jobs[finding["key"]] = jobs.get(finding["key"], 0) + 1
    return WorkshopProfile(
        **card.model_dump(), kind=workshop.kind,
        phone=workshop.phone, accepts_quotes=get_settings().workshop_quotes_enabled, hours=workshop.hours, services=workshop.services,
        cover=next((image_url(key) for key, kind in images if kind == "cover"), None),
        photos=[ImageLink(id=key, url=image_url(key)) for key, kind in images if kind == "photo"],
        matches=[RepairMatch(key=item.key, label=item.label, note=item.note, jobs=jobs.get(item.key, 0))
                 for item in await pending_findings(db, inspection) if item.key in workshop.repairs],
        stars={stars: sum(request.stars == stars for request, _ in done) for stars in range(5, 0, -1)},
        reviews=[WorkshopReview(author=first_name(name), vehicle=request.vehicle,
                                repairs=", ".join(item["label"] for item in request.findings), stars=request.stars,
                                comment=request.comment,
                                date=request.finished_at.astimezone(ZoneInfo(workshop.timezone)).date())
                 for request, name in done[:RECENT_REVIEWS]],
    )


async def image_bytes(db: AsyncSession, image_id: UUID) -> bytes:
    image = await db.scalar(select(WorkshopImage).options(undefer(WorkshopImage.data)).join(Workshop).where(
        WorkshopImage.id == image_id))
    if image is None:
        raise HTTPException(404, detail={"code": "WORKSHOP_IMAGE_NOT_FOUND"})
    return image.data
