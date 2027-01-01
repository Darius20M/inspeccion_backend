from base64 import b64encode
from datetime import UTC

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.bookings.models.booking import Booking
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.companies.models.company import Company
from app.modules.companies.models.workspace import CompanyImage
from app.modules.companies.services.public_page import company_images
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.inspections.models.inspection import Inspection
from app.modules.inspections.models.rating import InspectionRating
from app.modules.pricing.models.rate import ProviderRate, Quote
from app.modules.providers.models.provider import Provider
from app.modules.providers.schemas.provider import PublicProviderProfile, PublicProviderReview
from app.modules.providers.services.provider import provider_view
from app.modules.requests.models.inspection_request import InspectionRequest


# Internal eligibility tags are never rendered verbatim as public credentials.
SPECIALTIES = {
    "scanner": "diagnostics",
    "obd": "diagnostics",
    "obd2": "diagnostics",
    "diagnostics": "diagnostics",
    "paint_meter": "bodywork",
    "paint-meter": "bodywork",
    "battery_tester": "battery",
    "battery-tester": "battery",
    "hybrid": "hybrid",
    "electric": "electric",
}
LANGUAGES = {"es", "en", "fr", "ht", "pt"}


def provider_bookings(provider: Provider):
    return (
        select(Booking.id).select_from(Booking)
        .join(InspectionRequest, InspectionRequest.id == Booking.request_id)
        .join(Quote, Quote.id == InspectionRequest.quote_id)
        .join(ProviderRate, ProviderRate.id == Quote.rate_id)
        .where(ProviderRate.provider_id == provider.id, InspectionRequest.status == "confirmed")
    )


def provider_ratings():
    return (
        select(ProviderRate.provider_id, func.count().label("rating_count"), func.avg(InspectionRating.stars).label("rating"))
        .select_from(InspectionRating)
        .join(Booking, Booking.id == InspectionRating.booking_id)
        .join(InspectionRequest, InspectionRequest.id == Booking.request_id)
        .join(Quote, Quote.id == InspectionRequest.quote_id)
        .join(ProviderRate, ProviderRate.id == Quote.rate_id)
        .group_by(ProviderRate.provider_id)
    )


async def public_profile(db: AsyncSession, provider: Provider) -> PublicProviderProfile:
    details = {}
    pictures: dict = {"cover": None, "photos": []}
    specialties = []
    if provider.evaluator_id is not None:
        evaluator = await db.get(EvaluatorProfile, provider.evaluator_id)
        if evaluator is not None:
            details = evaluator.personal_details or {}
            specialties = sorted({SPECIALTIES[tag] for tag in evaluator.capabilities if tag in SPECIALTIES})

    if provider.company_id is not None:
        company = await db.get(Company, provider.company_id)
        pictures = await company_images(db, provider.company_id)
        logo = await db.scalar(select(CompanyImage.data).where(CompanyImage.id == pictures["logo"].id)) if pictures["logo"] else None
        details = {"bio": company.description, "photo": b64encode(logo).decode("ascii") if logo else None}

    row = (await db.execute(provider_ratings().where(ProviderRate.provider_id == provider.id))).one_or_none()
    bookings = provider_bookings(provider)
    completed = await db.scalar(bookings.with_only_columns(func.count(Inspection.id))
        .join(Inspection, Inspection.booking_id == Booking.id)
        .join(CalendarBlock, CalendarBlock.id == Booking.calendar_block_id)
        .where(Inspection.status == "submitted", CalendarBlock.status == "completed"))
    reviews = (await db.execute(bookings.with_only_columns(InspectionRating.stars, InspectionRating.comment,
                                                          InspectionRating.created_at, InspectionRating.reply)
        .join(InspectionRating, InspectionRating.booking_id == Booking.id)
        .where(InspectionRating.publish_comment.is_(True), InspectionRating.comment.is_not(None),
               InspectionRating.hidden_at.is_(None))
        .order_by(InspectionRating.created_at.desc(), InspectionRating.booking_id.desc()).limit(5))).all()
    return PublicProviderProfile(
        cover_url=pictures["cover"].url if pictures["cover"] else None, photo_urls=[picture.url for picture in pictures["photos"]],
        **provider_view(provider).model_dump(),
        city=details.get("city") or None,
        bio=details.get("bio") or None,
        photo=details.get("photo") or None,
        rating=float(row.rating) if row is not None else None,
        rating_count=row.rating_count if row is not None else 0,
        completed_inspections=completed,
        experience_years=details.get("experience_years"),
        service_languages=[language for language in (details.get("service_languages") or []) if language in LANGUAGES],
        specialties=specialties,
        recent_reviews=[PublicProviderReview(stars=stars, comment=comment, date=created_at.astimezone(UTC).date(), reply=reply)
                        for stars, comment, created_at, reply in reviews],
    )
