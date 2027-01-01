from dataclasses import dataclass
from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import now
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.journey import BookingJourney
from app.modules.checkout.models.checkout import Checkout, CheckoutQuote
from app.modules.checkout.repositories.customer_confirmation import accepted_offer
from app.modules.checkout.schemas.checkout import CancellationPreview, CancellationTerms
from app.modules.inspections.models.inspection import Inspection
from app.modules.payments.models.payment import Payment, PayPalSandboxOrder
from app.modules.payments.services.paypal_sandbox import METHOD as PAYPAL, usd_minor
from app.modules.pricing.models.rate import Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.rewards.services.pricing import final_price


def terms_for_quote(quote: CheckoutQuote) -> CancellationTerms | None:
    settings = get_settings()
    terms = quote.details["rules"].get("cancellation")
    if settings.app_env != "prod" and settings.cancellation_fees_test_enabled and terms:
        return CancellationTerms.model_validate(terms)
    return None


def require_acceptance(quote: CheckoutQuote) -> None:
    if terms_for_quote(quote) and not accepted(quote):
        raise HTTPException(409, detail={"code": "CANCELLATION_POLICY_ACCEPTANCE_REQUIRED"})


def accepted(quote: CheckoutQuote) -> bool:
    return quote.details.get("cancellation_acceptance", {}).get("policy_id") == str(quote.policy_id)


@dataclass(frozen=True)
class Evidence:
    assigned_at: datetime | None = None
    starts_at: datetime | None = None
    travel_verified: bool = False
    arrived_verified: bool = False
    work_recorded: bool = False
    submitted: bool = False


def stage_rate(terms: CancellationTerms, evidence: Evidence, at: datetime, *, scheduled: bool, home: bool) -> tuple[str, int]:
    if evidence.submitted:
        return "completed", 0
    if evidence.assigned_at is None:
        return "searching", 0
    if at < evidence.assigned_at + timedelta(minutes=terms.grace_minutes):
        return "grace", 0
    if evidence.work_recorded:
        return "inspection_started", terms.started_bps
    if home and evidence.arrived_verified:
        return "arrived", terms.arrived_bps
    if home and evidence.travel_verified:
        return "en_route", terms.en_route_bps
    if (scheduled or not home) and evidence.starts_at:
        chargeable = at >= evidence.starts_at - timedelta(minutes=terms.scheduled_window_minutes)
        # A center providing immediate service reserves a slot without a travel charge.
        return ("late_reservation", terms.scheduled_bps) if chargeable else ("scheduled_free", 0)
    return "assigned", terms.assigned_bps


def proportion(amount: int, bps: int) -> int:
    return (amount * bps + 5_000) // 10_000


def grace_remaining_minutes(terms: CancellationTerms, assigned_at: datetime | None, at: datetime) -> int | None:
    if assigned_at is None:
        return None
    ends = assigned_at + timedelta(minutes=terms.grace_minutes)
    remaining = (ends - at).total_seconds()
    if remaining <= 0:
        return None
    return max(1, int((remaining + 59) // 60))


async def preview(
    db: AsyncSession, quote: CheckoutQuote, checkout: Checkout, payment: Payment | None,
    *, waive: bool = False, legacy_live: bool = False,
) -> CancellationPreview:
    held = payment.amount_minor if payment and payment.status == "authorized" else 0
    currency = payment.currency if payment else quote.price["currency"]
    home = quote.details.get("modality") == "home"
    scheduled = quote.timing == "scheduled"
    terms = terms_for_quote(quote)
    stage, fee = "free", 0
    grace_minutes: int | None = None
    if quote.details.get("cancellation_waiver"):
        stage = "waived"
    elif held and not waive and checkout.status == "assigned":
        at = now()
        offer = await db.scalar(accepted_offer(checkout.id))
        price = final_price(quote, offer)
        rules = quote.details["rules"]
        if terms and accepted(quote) and payment.provider_id:
            record = (await db.execute(select(Booking, BookingJourney, Inspection, Quote.starts_at)
                .join(InspectionRequest, InspectionRequest.id == Booking.request_id)
                .join(Quote, Quote.id == InspectionRequest.quote_id)
                .outerjoin(BookingJourney, BookingJourney.booking_id == Booking.id)
                .outerjoin(Inspection, Inspection.booking_id == Booking.id)
                .where(Booking.request_id == checkout.request_id))).one_or_none()
            if record:
                booking, journey, inspection, starts_at = record
                proof = Evidence(booking.confirmed_at, starts_at,
                                 bool(journey and journey.travel_verified_at),
                                 bool(journey and journey.arrival_verified_at),
                                 bool(inspection and inspection.answers),
                                 bool(inspection and inspection.status == "submitted"))
                stage, bps = stage_rate(terms, proof, at, scheduled=scheduled, home=home)
                fee = min(held, terms.cap_minor, proportion(price["total_minor"], bps))
                grace_minutes = grace_remaining_minutes(terms, proof.assigned_at, at)
        elif not rules.get("cancellation") and not legacy_live:
            if (quote.starts_at - at).total_seconds() <= rules["cancellation_window_minutes"] * 60:
                stage, fee = "legacy", min(held, proportion(price["total_minor"], rules["cancellation_fee_bps"]))
    if fee and payment and payment.mode == PAYPAL:
        order = await db.get(PayPalSandboxOrder, quote.id)
        if order is None or not usd_minor(fee, order.dop_per_usd):
            fee = 0
    return CancellationPreview(
        fee_minor=fee, release_minor=max(0, held - fee), currency=currency, stage=stage,
        held_minor=held, grace_remaining_minutes=grace_minutes, home=home, scheduled=scheduled,
        terms=terms,
    )


def require_confirmed_amount(preview: CancellationPreview, confirmed_minor: int | None, *, legacy: bool = False) -> None:
    if preview.stage == "completed":
        raise HTTPException(409, detail={"code": "BOOKING_ALREADY_COMPLETED"})
    if (confirmed_minor is not None and preview.fee_minor != confirmed_minor) or (
        confirmed_minor is None and preview.fee_minor > 0 and not legacy
    ):
        raise HTTPException(409, detail={"code": "CANCELLATION_AMOUNT_CHANGED"})
