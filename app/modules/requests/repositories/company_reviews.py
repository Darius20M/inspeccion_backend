from uuid import UUID

from sqlalchemy import func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.bookings.models.booking import Booking
from app.modules.checkout.models.checkout import Checkout, CheckoutQuote
from app.modules.checkout.repositories.activity_vehicles import activity_vehicles
from app.modules.inspections.models.rating import InspectionRating
from app.modules.pricing.models.rate import Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.schemas.inspection_request import CompanyReview, CompanyReviews, ReviewTotals
from app.modules.users.models.user import User


def visible_comment(rating: InspectionRating) -> dict:
    """The company only reads what the customer agreed to publish; the stars always count."""
    return {"comment": rating.comment if rating.publish_comment and not rating.hidden_at else None,
            "comment_private": bool(rating.comment and not rating.publish_comment)}


def _totals(counts: dict[int, int]) -> dict:
    count = sum(counts.values())
    return {"count": count, "average": sum(stars * total for stars, total in counts.items()) / count if count else None,
            "by_stars": [counts.get(stars, 0) for stars in (5, 4, 3, 2, 1)]}


async def company_reviews(db: AsyncSession, company_id: UUID, evaluator_id: UUID | None, before: UUID | None, limit: int) -> CompanyReviews:
    """Ratings of appointments done for this company, never those an evaluator got elsewhere."""
    ratings = (select(InspectionRating).join(Booking, Booking.id == InspectionRating.booking_id)
               .join(InspectionRequest, InspectionRequest.id == Booking.request_id).where(InspectionRequest.company_id == company_id))
    people: dict[UUID, dict[int, int]] = {}
    everyone: dict[int, int] = {}
    for person, stars, total in await db.execute(
        ratings.with_only_columns(InspectionRating.evaluator_id, InspectionRating.stars, func.count())
        .group_by(InspectionRating.evaluator_id, InspectionRating.stars)
    ):
        people.setdefault(person, {})[stars] = total
        everyone[stars] = everyone.get(stars, 0) + total
    latest = dict((await db.execute(
        ratings.with_only_columns(InspectionRating.evaluator_id, InspectionRating.comment)
        .where(InspectionRating.publish_comment.is_(True), InspectionRating.hidden_at.is_(None)).distinct(InspectionRating.evaluator_id)
        .order_by(InspectionRating.evaluator_id, InspectionRating.created_at.desc(), InspectionRating.booking_id.desc())
    )).tuples().all())

    order = (InspectionRating.created_at, InspectionRating.booking_id)
    page = ratings.where(InspectionRating.evaluator_id == evaluator_id) if evaluator_id else ratings
    if before is not None:
        cursor = ratings.with_only_columns(*order).where(InspectionRating.booking_id == before)
        page = page.where(tuple_(*order) < cursor.scalar_subquery())
    customer, evaluator = User.__table__.alias("customer"), User.__table__.alias("evaluator")
    rows = (await db.execute(
        page.join(Quote, Quote.id == InspectionRequest.quote_id).join(customer, customer.c.id == Quote.customer_id)
        .join(evaluator, evaluator.c.id == InspectionRating.evaluator_id)
        .outerjoin(Checkout, Checkout.request_id == InspectionRequest.id).outerjoin(CheckoutQuote, CheckoutQuote.id == Checkout.id)
        .add_columns(Quote.id.label("quote_id"), InspectionRequest.id.label("request_id"),
                     customer.c.full_name.label("customer"), evaluator.c.full_name.label("evaluator"),
                     CheckoutQuote.details["vehicle_description"].as_string().label("vehicle"))
        .order_by(*(column.desc() for column in order)).limit(limit)
    )).all()
    vehicles = await activity_vehicles(db, [row.quote_id for row in rows])
    return CompanyReviews(
        **_totals(everyone),
        evaluators=[ReviewTotals(evaluator_id=person, latest_comment=latest.get(person), **_totals(counts)) for person, counts in people.items()],
        reviews=[CompanyReview(
            booking_id=row.InspectionRating.booking_id, request_id=row.request_id, stars=row.InspectionRating.stars,
            created_at=row.InspectionRating.created_at, customer_name=row.customer,
            evaluator={"id": row.InspectionRating.evaluator_id, "full_name": row.evaluator},
            vehicle_description=vehicles.get(row.quote_id, {}).get("vehicle_description") or row.vehicle,
            vehicle_photo_url=vehicles.get(row.quote_id, {}).get("vehicle_photo_url"), reply=row.InspectionRating.reply, replied_at=row.InspectionRating.replied_at,
            **visible_comment(row.InspectionRating),
        ) for row in rows],
    )
