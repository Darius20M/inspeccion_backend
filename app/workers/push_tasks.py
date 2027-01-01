"""Entregar avisos al servicio Push de Expo y consultar sus recibos."""

import asyncio
import sys
from datetime import timedelta
from logging import getLogger
from uuid import UUID

import httpx
from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import now
from app.db.session import get_engine
from app.integrations.apns import Apns, apns_ready
from app.modules.auth.models.authentication import AuthSession
from app.modules.auth.services.authentication import active_session
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.journey import BookingJourney
from app.modules.checkout.models.checkout import Checkout, CheckoutOffer, CheckoutQuote
from app.modules.inspections.models.inspection import Inspection
from app.modules.notifications.models.push import PushDelivery, PushDevice
from app.modules.notifications.services.journey_activity import close_channel, close_offer, deliver_activity, deliver_offer
from app.modules.notifications.services.journey_card import journey_card
from app.modules.notifications.services.offer_card import offer_card, ready_card
from app.modules.notifications.services.push import CARD_VERSION, COPY, EVALUATOR_ALERTS, TEXTS_KEY
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.platform.models import Announcement
from app.modules.platform.settings import setting
from app.modules.pricing.models.rate import Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.users.models.user import User

BASE = "https://exp.host/--/api/v2/push/"


def backoff(attempts: int) -> timedelta:
    return timedelta(seconds=min(900, 15 * 2 ** attempts))


async def reminder_current(db: AsyncSession, job: PushDelivery) -> bool:
    starts_at = await db.scalar(select(Quote.starts_at).join(InspectionRequest, InspectionRequest.quote_id == Quote.id)
                                .join(Booking, Booking.request_id == InspectionRequest.id)
                                .outerjoin(BookingJourney, BookingJourney.booking_id == Booking.id)
                                .where(Booking.id == job.target_id, InspectionRequest.status == "confirmed",
                                       BookingJourney.departed_at.is_(None)))
    return starts_at is not None and job.event_key.endswith(f":{int(starts_at.timestamp())}")


async def notice_words(db: AsyncSession, job: PushDelivery) -> tuple[str, str] | None:
    """The words an administrator wrote, or the ones that come with the platform."""
    if job.kind == "announcement":
        row = await db.get(Announcement, job.target_id)
        return (row.title, row.body) if row else None
    title, body = (await setting(db, TEXTS_KEY)).get(job.kind) or COPY[job.kind]
    return title, body


LIVE_KINDS = {"live_booking", "live_replacing", "live_unfulfilled"}


async def live_notice_current(db: AsyncSession, job: PushDelivery) -> bool:
    checkout = await db.scalar(select(Checkout).join(CheckoutQuote, CheckoutQuote.id == Checkout.id).where(
        Checkout.id == job.target_id, CheckoutQuote.customer_id == job.user_id, CheckoutQuote.timing == "now",
    ))
    if checkout is None:
        return False
    if job.kind == "live_unfulfilled":
        return checkout.status == "unfulfilled"
    event_id = UUID(job.event_key.split(":", 1)[1])
    if job.kind == "live_booking":
        if checkout.status != "assigned" or checkout.request_id is None:
            return False
        completed = select(Inspection.id).where(Inspection.booking_id == Booking.id,
                                                Inspection.status == "submitted").exists()
        return bool(await db.scalar(select(Booking.id).join(InspectionRequest, InspectionRequest.id == Booking.request_id).where(
            Booking.id == event_id, Booking.request_id == checkout.request_id, InspectionRequest.status == "confirmed", ~completed,
        )))
    if checkout.status != "searching":
        return False
    latest = await db.scalar(select(BookingJourney.booking_id).join(
        Booking, Booking.id == BookingJourney.booking_id,
    ).join(InspectionRequest, InspectionRequest.id == Booking.request_id).where(
        BookingJourney.replacement_checkout_id == checkout.id, InspectionRequest.status == "cancelled",
    ).order_by(InspectionRequest.cancelled_at.desc(), BookingJourney.booking_id.desc()).limit(1))
    return latest == event_id


async def deliver_one(db: AsyncSession, client: httpx.AsyncClient, apns: Apns | None = None) -> bool:
    timestamp = now()
    job = await db.scalar(select(PushDelivery).where(PushDelivery.next_attempt <= timestamp)
        .order_by(PushDelivery.next_attempt).limit(1).with_for_update(skip_locked=True))
    if job is None:
        return False
    device = await db.get(PushDevice, job.token)
    if device is None or device.user_id != job.user_id or not active_session(
        await db.get(AuthSession, device.session_id), await db.get(User, device.user_id),
    ):
        job.next_attempt = None
        return True
    card: dict | None = None
    if job.ticket is None:
        if get_settings().expo_push_evaluator_only:
            profile = await db.get(EvaluatorProfile, job.user_id)
            if job.kind not in EVALUATOR_ALERTS or profile is None or profile.status != "approved":
                job.next_attempt = None
                return True
        if job.expires_at <= timestamp:
            job.next_attempt = None
            return True
        if job.kind in LIVE_KINDS and not await live_notice_current(db, job):
            job.next_attempt = None
            return True
        if job.kind in {"visit_reminder", "customer_ready"} and not await reminder_current(db, job):
            job.next_attempt = None
            return True
        if job.kind == "offer_closed":
            if apns:
                await close_offer(db, apns, job, device, timestamp)
            job.next_attempt = None
            return True
        if job.kind in {"offer", "scheduled_offer", "company_offer"}:
            offer = await db.get(CheckoutOffer, UUID(job.event_key.split(":", 1)[1]))
            if offer is None or offer.status != "offered" or not offer.expires_at or offer.expires_at <= timestamp:
                job.next_attempt = None
                return True
        if job.kind in {"offer", "customer_ready"} and device.card_version >= CARD_VERSION:
            if job.kind == "offer":
                card = await offer_card(db, job, device)
                if card and device.activity_token:
                    if apns and await deliver_offer(db, apns, job, device, card, timestamp):
                        job.next_attempt = None
                        return True
                    card = None
            elif not device.activity_token:
                card = await ready_card(db, job)
        if job.kind == "journey":
            wanted = device.journey_card or (apns and device.activity_token)
            card = await journey_card(db, job, device, timestamp) if wanted else None
            if card is None:
                job.next_attempt = None
                return True
            if not device.journey_card:
                job.attempts += 1
                delivered = await deliver_activity(db, apns, job, device, card, timestamp)
                job.next_attempt = None if delivered or job.attempts >= 8 else timestamp + backoff(job.attempts)
                return True

    job.attempts += 1
    try:
        if job.ticket:
            response = await client.post(BASE + "getReceipts", json={"ids": [job.ticket]})
            response.raise_for_status()
            result = response.json().get("data", {}).get(job.ticket)
        else:
            message = {
                "to": job.token, "ttl": max(1, int((job.expires_at - timestamp).total_seconds())),
                "data": {"kind": job.kind, "target": str(job.target_id), "recipient": str(job.user_id)},
            }
            if card is not None:
                # Without title or body Android hands the data to the app, which draws the card.
                message["priority"] = "high"
                message["data"] |= card
            else:
                words = await notice_words(db, job)
                if words is None:
                    job.next_attempt = None
                    return True
                title, body = words
                message |= {
                    "title": title, "body": body, "sound": "default", "channelId": "citas",
                    "priority": "high" if job.kind in EVALUATOR_ALERTS or job.kind == "company_offer" else "default",
                }
            response = await client.post(BASE + "send", json=message)
            response.raise_for_status()
            result = response.json().get("data")
    except (httpx.HTTPError, ValueError):
        result = None
    if not isinstance(result, dict):
        job.next_attempt = timestamp + backoff(job.attempts) if job.attempts < 8 else None
    elif result.get("status") == "ok" and not job.ticket and isinstance(result.get("id"), str):
        job.ticket = result["id"]
        job.attempts = 0
        job.next_attempt = timestamp + timedelta(minutes=15)
    else:
        error = (result.get("details") or {}).get("error")
        if error == "DeviceNotRegistered":
            await db.delete(device)
        elif error == "MessageRateExceeded" and job.attempts < 8:
            job.ticket = None
            job.next_attempt = timestamp + backoff(job.attempts)
        else:
            job.next_attempt = None
    return True


async def run() -> None:
    settings = get_settings()
    if not settings.expo_push_enabled:
        return
    headers = {"Authorization": "Bearer " + settings.expo_push_access_token.get_secret_value()} if settings.expo_push_access_token else {}
    async with httpx.AsyncClient(headers=headers, timeout=8) as client, httpx.AsyncClient(http2=True, timeout=8) as apple:
        apns = Apns(apple) if apns_ready() else None
        while True:
            try:
                async with AsyncSession(get_engine()) as db, db.begin():
                    handled = await deliver_one(db, client, apns) or bool(apns and await close_channel(db, apns))
                    if not handled:
                        await db.execute(delete(PushDelivery).where(PushDelivery.next_attempt.is_(None),
                            PushDelivery.expires_at < now() - timedelta(days=2)))
            except SQLAlchemyError as error:
                getLogger(__name__).warning("Push outbox unavailable (%s)", type(error).__name__)
                handled = False
            if not handled:
                await asyncio.sleep(3)


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(run())
