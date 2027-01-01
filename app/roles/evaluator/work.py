"""Lo que el evaluador ve de su trabajo: reseñas, mensajes y sus números de cada mes."""
from collections import defaultdict
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Database
from app.core.security import now
from app.modules.auth.repositories.authentication import audit
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.journey import BookingMessage
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.checkout.repositories.activity_vehicles import appointment_vehicles
from app.modules.companies.models.company import Company
from app.modules.companies.schemas.workspace import ReviewReplyInput
from app.modules.companies.services.reports import MONTHS_SHOWN, day_start, shift_month
from app.modules.companies.services.team_pay import salary, share, terms_by_person
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.inspections.models.inspection import Inspection
from app.modules.inspections.models.rating import InspectionRating
from app.modules.markets.models.market import Market
from app.modules.memberships.models.membership import CompanyMembership
from app.modules.pricing.models.rate import Quote
from app.modules.providers.models.provider import Provider
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.repositories.company_payments import DEFAULT_CURRENCY, DEFAULT_TIMEZONE, payments_between, provider_market
from app.modules.requests.repositories.inspection_request import assigned_evaluator_access
from app.modules.rewards.models.reward import InspectionTip
from app.modules.users.models.user import User

router = APIRouter(prefix="/me/evaluator", tags=["evaluator work"], dependencies=[Depends(auth_ip_budget)])
LOW_RATING = 3
CONVERSATIONS = 60


class OwnReview(BaseModel):
    booking_id: UUID
    inspection_id: UUID | None
    customer_name: str
    stars: int
    comment: str | None
    created_at: datetime
    vehicle_description: str | None
    vehicle_photo_url: str | None
    company: str | None
    reply: str | None
    replied_at: datetime | None
    # Only what everybody can read has an answer, and for a company's job the company gives it.
    can_reply: bool


class OwnReviews(BaseModel):
    count: int
    average: float | None
    by_stars: list[int]
    unanswered: int
    latest_comment: str | None
    reviews: list[OwnReview]
    more: bool


class EvaluatorConversation(BaseModel):
    booking_id: UUID
    customer_name: str
    customer_phone: str | None
    vehicle_description: str | None
    vehicle_photo_url: str | None
    starts_at: datetime
    open: bool
    last_body: str | None
    last_photo: bool
    last_mine: bool
    last_at: datetime
    unread: int


class VehicleWork(BaseModel):
    name: str
    jobs: int
    amount_minor: int


class MonthWork(BaseModel):
    month: str
    income_minor: int
    tips_minor: int
    jobs: int
    average_rating: float | None
    vehicles: list[VehicleWork]


class WorkReport(BaseModel):
    currency: str
    timezone: str
    months: list[MonthWork]


async def reader(db: Database, identity: CurrentUser) -> UUID:
    evaluator = await db.get(EvaluatorProfile, identity.user.id)
    if evaluator is None or evaluator.status != "approved":
        raise HTTPException(403, detail={"code": "APPROVED_EVALUATOR_REQUIRED"})
    return identity.user.id


Evaluator = Annotated[UUID, Depends(reader)]
PUBLIC = InspectionRating.publish_comment.is_(True) & InspectionRating.hidden_at.is_(None)
ANSWERABLE = PUBLIC & InspectionRequest.company_id.is_(None)


def own_ratings(evaluator_id: UUID):
    return (select(InspectionRating).join(Booking, Booking.id == InspectionRating.booking_id)
            .join(InspectionRequest, InspectionRequest.id == Booking.request_id).where(InspectionRating.evaluator_id == evaluator_id))


@router.get("/reviews", response_model=OwnReviews)
async def own_reviews(db: Database, evaluator: Evaluator, show: Literal["all", "unanswered", "low"] = "all", before: UUID | None = None,
                      limit: Annotated[int, Query(ge=1, le=50)] = 15):
    ratings = own_ratings(evaluator)
    counts = dict((await db.execute(ratings.with_only_columns(InspectionRating.stars, func.count()).group_by(InspectionRating.stars))).tuples().all())
    count = sum(counts.values())
    waiting = ANSWERABLE & InspectionRating.reply.is_(None)
    order = (InspectionRating.created_at, InspectionRating.booking_id)
    newest = [column.desc() for column in order]
    page = ratings.where(waiting) if show == "unanswered" else ratings.where(InspectionRating.stars <= LOW_RATING) if show == "low" else ratings
    if before is not None:
        cursor = ratings.with_only_columns(*order).where(InspectionRating.booking_id == before)
        page = page.where(tuple_(*order) < cursor.scalar_subquery())
    rows = (await db.execute(
        page.join(Quote, Quote.id == InspectionRequest.quote_id).join(User, User.id == Quote.customer_id)
        .outerjoin(Company, Company.id == InspectionRequest.company_id).outerjoin(Inspection, Inspection.booking_id == Booking.id)
        .add_columns(Quote.id.label("quote_id"), User.full_name, Company.brand_name, Inspection.id.label("inspection_id"), ANSWERABLE.label("can_reply"))
        .order_by(*newest).limit(limit + 1))).all()
    vehicles = await appointment_vehicles(db, [row.quote_id for row in rows[:limit]])
    return OwnReviews(
        count=count, average=sum(stars * total for stars, total in counts.items()) / count if count else None,
        by_stars=[counts.get(stars, 0) for stars in range(5, 0, -1)],
        unanswered=int(await db.scalar(ratings.where(waiting).with_only_columns(func.count())) or 0),
        latest_comment=await db.scalar(ratings.where(InspectionRating.comment.is_not(None)).with_only_columns(InspectionRating.comment).order_by(*newest).limit(1)),
        more=len(rows) > limit,
        reviews=[OwnReview(
            booking_id=row.InspectionRating.booking_id, inspection_id=row.inspection_id, customer_name=row.full_name, stars=row.InspectionRating.stars,
            comment=row.InspectionRating.comment, created_at=row.InspectionRating.created_at,
            vehicle_description=vehicles.get(row.quote_id, {}).get("vehicle_description"), vehicle_photo_url=vehicles.get(row.quote_id, {}).get("vehicle_photo_url"),
            company=row.brand_name, reply=row.InspectionRating.reply, replied_at=row.InspectionRating.replied_at, can_reply=row.can_reply)
            for row in rows[:limit]])


@router.put("/reviews/{booking_id}/reply", status_code=204)
async def reply_review(booking_id: UUID, data: ReviewReplyInput, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    row = (await db.execute(own_ratings(actor.id).where(InspectionRating.booking_id == booking_id)
                            .add_columns(InspectionRequest.company_id).with_for_update(of=InspectionRating))).one_or_none()
    if row is None:
        raise HTTPException(404, detail={"code": "REVIEW_NOT_FOUND"})
    rating = row.InspectionRating
    if row.company_id:
        raise HTTPException(403, detail={"code": "REVIEW_BELONGS_TO_COMPANY"})
    if not rating.publish_comment or rating.hidden_at:
        raise HTTPException(409, detail={"code": "REVIEW_NOT_PUBLIC"})
    rating.reply, rating.replied_at = data.reply, now()
    audit(db, "evaluator_review_replied", actor.id, booking_id)


@router.get("/conversations", response_model=list[EvaluatorConversation])
async def own_conversations(db: Database, evaluator: Evaluator):
    """Those with messages and the open appointments, where the evaluator may want to write first."""
    last = select(BookingMessage).where(BookingMessage.booking_id == Booking.id).order_by(
        BookingMessage.created_at.desc(), BookingMessage.id.desc()).limit(1).correlate(Booking).lateral()
    unread = select(func.count(BookingMessage.id)).where(
        BookingMessage.booking_id == Booking.id, BookingMessage.sender_id == Quote.customer_id, BookingMessage.read_at.is_(None),
    ).correlate(Booking, Quote).scalar_subquery()
    open_visit = (InspectionRequest.status == "confirmed") & func.coalesce(Inspection.status != "submitted", True)
    at = func.coalesce(last.c.created_at, Booking.confirmed_at)
    rows = (await db.execute(
        select(Booking.id, User.full_name, User.phone, Quote.id.label("quote_id"), Quote.starts_at, open_visit.label("open"), last.c.body, last.c.sender_id,
               at.label("at"), unread.label("unread"))
        .select_from(Booking).join(InspectionRequest, InspectionRequest.id == Booking.request_id).join(Quote, Quote.id == InspectionRequest.quote_id)
        .join(CalendarBlock, CalendarBlock.id == Booking.calendar_block_id).join(User, User.id == Quote.customer_id)
        .outerjoin(Inspection, Inspection.booking_id == Booking.id).outerjoin(last, last.c.booking_id == Booking.id)
        .where(assigned_evaluator_access(evaluator), last.c.id.is_not(None) | open_visit)
        .order_by(at.desc(), Booking.id).limit(CONVERSATIONS))).all()
    vehicles = await appointment_vehicles(db, [row.quote_id for row in rows])
    return [EvaluatorConversation(
        booking_id=row.id, customer_name=row.full_name, customer_phone=row.phone if row.open else None,
        vehicle_description=vehicles.get(row.quote_id, {}).get("vehicle_description"),
        vehicle_photo_url=vehicles.get(row.quote_id, {}).get("vehicle_photo_url"), starts_at=row.starts_at, open=row.open, last_body=row.body or None,
        last_photo=row.body == "", last_mine=row.sender_id == evaluator, last_at=row.at, unread=row.unread) for row in rows]


async def work_report(db: AsyncSession, evaluator_id: UUID) -> WorkReport:
    """What the person earned: all of it when working alone, the part that was agreed when working for a company."""
    own = (await db.execute(select(Provider.id, Market.timezone, Market.currency).join(Market, Market.id == Provider.market_id)
                            .where(Provider.evaluator_id == evaluator_id))).one_or_none()
    companies = list(await db.scalars(select(CompanyMembership.company_id).where(
        CompanyMembership.user_id == evaluator_id, CompanyMembership.role == "EVALUATOR").order_by(CompanyMembership.company_id)))
    shops = [(company, *await provider_market(db, company)) for company in companies]
    timezone, currency = (own.timezone, own.currency) if own else shops[0][2:] if shops else (DEFAULT_TIMEZONE, DEFAULT_CURRENCY)
    zone = ZoneInfo(timezone)
    current = now().astimezone(zone).date().replace(day=1)
    first = shift_month(current, 1 - MONTHS_SHOWN)
    start, end = day_start(first, zone), day_start(shift_month(current, 1), zone)
    earned: list[tuple[datetime, str, str | None, int]] = []
    if own:
        earned += [(line.paid_at, line.kind, line.vehicle_class, line.amount_minor) for line in await payments_between(db, own.id, currency, start, end)]
    fixed: dict[str, int] = defaultdict(int)
    for company_id, provider_id, _, money in shops:
        if provider_id is None or money != currency:
            continue
        history = (await terms_by_person(db, company_id)).get(evaluator_id, [])
        earned += [(line.paid_at, line.kind, line.vehicle_class, share(line, history))
                   for line in await payments_between(db, provider_id, currency, start, end) if line.evaluator and line.evaluator.id == evaluator_id]
        for index in range(MONTHS_SHOWN):
            month = shift_month(first, index)
            fixed[month.strftime("%Y-%m")] += salary(history, day_start(month, zone), day_start(shift_month(month, 1), zone))

    def key(column):
        return func.to_char(func.timezone(timezone, column), "YYYY-MM").label("month")

    ratings = dict((await db.execute(select(key(InspectionRating.created_at), func.avg(InspectionRating.stars)).where(
        InspectionRating.evaluator_id == evaluator_id, InspectionRating.created_at >= start).group_by("month"))).tuples().all())
    tips = dict((await db.execute(select(key(InspectionTip.created_at), func.sum(InspectionTip.amount_minor)).where(
        InspectionTip.evaluator_id == evaluator_id, InspectionTip.currency == currency, InspectionTip.refunded_at.is_(None),
        InspectionTip.created_at >= start).group_by("month"))).tuples().all())
    months = []
    for index in range(MONTHS_SHOWN):
        name = shift_month(first, index).strftime("%Y-%m")
        lines = [line for line in earned if line[0].astimezone(zone).strftime("%Y-%m") == name]
        vehicles: dict[str, VehicleWork] = {}
        for _, kind, vehicle, amount in lines:
            work = vehicles.setdefault(vehicle or "Otro", VehicleWork(name=vehicle or "Otro", jobs=0, amount_minor=0))
            work.jobs += kind == "evaluation"
            work.amount_minor += amount
        months.append(MonthWork(
            month=name, income_minor=sum(line[3] for line in lines) + fixed[name], tips_minor=int(tips.get(name, 0)),
            jobs=sum(line[1] == "evaluation" for line in lines), average_rating=float(ratings[name]) if name in ratings else None,
            vehicles=sorted(vehicles.values(), key=lambda work: (-work.amount_minor, -work.jobs))))
    return WorkReport(currency=currency, timezone=timezone, months=months)


@router.get("/report", response_model=WorkReport)
async def own_report(db: Database, evaluator: Evaluator):
    return await work_report(db, evaluator)
