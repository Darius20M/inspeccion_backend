"""Tarjeta de seguimiento en iPhone: la abre, la actualiza y la cierra con la etapa que compone `journey_card`."""

import json
from datetime import datetime, timedelta
from logging import getLogger
from urllib.parse import urlencode
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.apns import Apns, ApnsError
from app.modules.bookings.models.booking import Booking
from app.modules.checkout.models.checkout import CheckoutOffer
from app.modules.markets.models.market import Market
from app.modules.notifications.models.push import JourneyActivity, PushDelivery, PushDevice
from app.modules.pricing.models.rate import Quote
from app.modules.requests.models.inspection_request import InspectionRequest

# Name and props of `src/modules/notifications/journey-activity.ios.tsx` in the app.
NAME = "SeguimientoCita"
LINK = "chequeao://tarjeta"
OPEN_STAGES = {"searching", "assigned", "en_route", "arrived", "in_progress"}
OFFER_NAME = "OfertaEvaluador"
OFFER_LINK = "chequeao://oferta"
# iOS retires an activity after eight hours and shows it up to four more.
LIFETIME = timedelta(hours=12)
ALERTS = {
    "searching": (("Buscando evaluador", "Guarda el teléfono, te avisamos."),
                  ("Finding an inspector", "Put your phone away, we will let you know.")),
    "assigned": (("Ya tienes evaluador", "Sigue tu cita en la pantalla bloqueada."),
                 ("You have an inspector", "Follow your appointment on your lock screen.")),
    "en_route": (("Tu evaluador va en camino", "Sigue el trayecto en la pantalla bloqueada."),
                 ("Your inspector is on the way", "Follow the trip on your lock screen.")),
    "arrived": (("Tu evaluador llegó", "Sigue la evaluación en la pantalla bloqueada."),
                ("Your inspector has arrived", "Follow the inspection on your lock screen.")),
    "in_progress": (("Comenzó tu evaluación", "Sigue el avance en la pantalla bloqueada."),
                    ("Your inspection has started", "Follow the progress on your lock screen.")),
}


async def local_time(db: AsyncSession, job: PushDelivery, timestamp: int) -> str:
    zone = await db.scalar(select(Market.timezone).join(Quote, Quote.market_id == Market.id)
                           .join(InspectionRequest, InspectionRequest.quote_id == Quote.id)
                           .join(Booking, Booking.request_id == InspectionRequest.id).where(Booking.id == job.target_id))
    return datetime.fromtimestamp(timestamp, ZoneInfo(zone)).strftime("%I:%M %p").lstrip("0")


async def content(db: AsyncSession, job: PushDelivery, device: PushDevice, card: dict) -> dict:
    props = {key: value for key, value in card.items() if key not in {"seq", "stale_at", "updated_at", "replaces", "photo"}}
    if card.get("updated_at"):
        props["updated"] = await local_time(db, job, card["updated_at"])
    props["language"] = device.activity_language or "es"
    props["url"] = LINK + "?" + urlencode({"target": job.target_id, "recipient": job.user_id, "stage": card["stage"]})
    if device.activity_assets:
        props["assets"] = device.activity_assets
    return {"name": NAME, "props": json.dumps(props, ensure_ascii=False, separators=(",", ":"))}


async def deliver_activity(
    db: AsyncSession, apns: Apns, job: PushDelivery, device: PushDevice, card: dict, at: datetime,
) -> bool:
    """Devuelve False si conviene reintentar."""
    activity = await db.get(JourneyActivity, (device.token, job.target_id))
    stage = card["stage"]
    if activity is None and card.get("replaces"):
        # The trip continues on the card that followed the search.
        activity = await db.get(JourneyActivity, (device.token, UUID(card["replaces"])))
        if activity is not None:
            if activity.ended:
                return True
            activity.target_id = job.target_id
    if activity is not None and activity.ended:
        return True
    if (activity is None or not activity.started) and stage not in OPEN_STAGES:
        return True
    aps: dict = {"timestamp": card["seq"] // 1000}
    if stage != "closed":
        aps["content-state"] = await content(db, job, device, card)
    if card.get("stale_at"):
        aps["stale-date"] = card["stale_at"]
    try:
        if activity is None:
            activity = JourneyActivity(device=device.token, target_id=job.target_id,
                                       channel_id=await apns.create_channel(), started=False, ended=False,
                                       close_after=at + LIFETIME)
            db.add(activity)
        if not activity.started:
            title, body = ALERTS[stage][device.activity_language == "en"]
            await apns.start(device.activity_token, {
                **aps, "event": "start", "input-push-channel": activity.channel_id,
                "attributes-type": "LiveActivityAttributes", "attributes": {},
                "alert": {"title": title, "body": body},
            }, job.expires_at)
            activity.started = True
        elif stage in OPEN_STAGES:
            await apns.broadcast(activity.channel_id, {**aps, "event": "update"}, job.expires_at,
                                 urgent=":progress:" not in job.event_key)
        else:
            shown = {"closed": timedelta(), "cancelled": timedelta(hours=1), "unfulfilled": timedelta(hours=1)}.get(stage, timedelta(hours=4))
            if stage == "closed":
                aps["content-state"] = await content(db, job, device, {**card, "stage": "cancelled"})
            await apns.broadcast(activity.channel_id, {
                **aps, "event": "end", "dismissal-date": int((at + shown).timestamp()) - (stage == "closed"),
            }, at + timedelta(hours=4), urgent=True)
            activity.ended = True
            activity.close_after = at + timedelta(hours=8)
    except httpx.HTTPError:
        return False
    except ApnsError as error:
        getLogger(__name__).warning("Journey activity rejected (%s)", error)
        if error.invalid_token:
            device.activity_token = None
            return True
        if error.missing_channel and activity is not None:
            activity.ended = True
            return True
        return False
    return True


def offer_content(device: PushDevice, card: dict) -> dict:
    props = {key: value for key, value in card.items() if key not in {"answer", "offered_at"}}
    props["language"] = device.activity_language or "es"
    # Both buttons open the app, which answers with the evaluator's own session.
    props["url"] = OFFER_LINK + "?" + urlencode({"offer": card["offer"], "recipient": device.user_id})
    if device.activity_assets:
        props["assets"] = device.activity_assets
    return {"name": OFFER_NAME, "props": json.dumps(props, ensure_ascii=False, separators=(",", ":"))}


async def deliver_offer(db: AsyncSession, apns: Apns, job: PushDelivery, device: PushDevice, card: dict, at: datetime) -> bool:
    """Abre la oferta en un iPhone. Si Apple no la acepta, el evaluador recibe el aviso normal."""
    offer_id = UUID(card["offer"])
    if await db.get(JourneyActivity, (device.token, offer_id)) is not None:
        return True
    english = device.activity_language == "en"
    try:
        channel = await apns.create_channel()
        db.add(JourneyActivity(device=device.token, target_id=offer_id, channel_id=channel, started=True, ended=False,
                               close_after=at + timedelta(hours=1)))
        await apns.start(device.activity_token, {
            "timestamp": int(at.timestamp()), "event": "start", "input-push-channel": channel,
            "attributes-type": "LiveActivityAttributes", "attributes": {}, "stale-date": card["expires_at"],
            "content-state": offer_content(device, card),
            "alert": {"title": "New request" if english else "Cliente disponible", "body": card["vehicle"], "sound": "default"},
        }, job.expires_at)
    except httpx.HTTPError:
        return False
    except ApnsError as error:
        getLogger(__name__).warning("Offer activity rejected (%s)", error)
        if error.invalid_token:
            device.activity_token = None
        return False
    await db.execute(insert(PushDelivery).values(
        token=device.token, user_id=job.user_id, event_key=f"offer_closed:{offer_id}", kind="offer_closed",
        target_id=job.target_id, expires_at=job.expires_at + timedelta(minutes=10), next_attempt=job.expires_at, attempts=0,
    ).on_conflict_do_nothing())
    return True


async def close_offer(db: AsyncSession, apns: Apns, job: PushDelivery, device: PushDevice, at: datetime) -> None:
    offer_id = UUID(job.event_key.split(":", 1)[1])
    activity = await db.get(JourneyActivity, (device.token, offer_id))
    offer = await db.get(CheckoutOffer, offer_id)
    if activity is None or activity.ended or offer is None:
        return
    taken = offer.status == "accepted"
    try:
        await apns.broadcast(activity.channel_id, {
            "timestamp": int(at.timestamp()), "event": "end",
            "dismissal-date": int((at + timedelta(minutes=10 if taken else 2)).timestamp()),
            "content-state": offer_content(device, {"stage": "offer_accepted" if taken else "offer_expired", "offer": str(offer_id)}),
        }, at + timedelta(minutes=10), urgent=True)
    except (httpx.HTTPError, ApnsError) as error:
        getLogger(__name__).warning("Offer activity not closed (%s)", type(error).__name__)
    activity.ended = True


async def close_channel(db: AsyncSession, apns: Apns) -> bool:
    """Apple admite 10 000 canales por app: cada tarjeta terminada libera el suyo."""
    at = datetime.now().astimezone()
    activity = await db.scalar(select(JourneyActivity).where(JourneyActivity.close_after <= at)
                               .order_by(JourneyActivity.close_after).limit(1).with_for_update(skip_locked=True))
    if activity is None:
        return False
    try:
        await apns.delete_channel(activity.channel_id)
    except (httpx.HTTPError, ApnsError) as error:
        if not (isinstance(error, ApnsError) and error.missing_channel):
            getLogger(__name__).warning("Journey channel not closed (%s)", type(error).__name__)
            activity.close_after = at + timedelta(hours=1)
            return False
    await db.delete(activity)
    return True
