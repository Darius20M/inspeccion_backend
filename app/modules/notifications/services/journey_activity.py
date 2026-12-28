"""Tarjeta de seguimiento en iPhone: la abre, la actualiza y la cierra con la etapa que compone `journey_card`."""

import json
from datetime import datetime, timedelta
from logging import getLogger
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.apns import Apns, ApnsError
from app.modules.bookings.models.booking import Booking
from app.modules.markets.models.market import Market
from app.modules.notifications.models.push import JourneyActivity, PushDelivery, PushDevice
from app.modules.pricing.models.rate import Quote
from app.modules.requests.models.inspection_request import InspectionRequest

# Name and props of `src/modules/notifications/journey-activity.ios.tsx` in the app.
NAME = "SeguimientoCita"
LINK = "chequeao://tarjeta"
OPEN_STAGES = {"en_route", "arrived", "in_progress"}
# iOS retires an activity after eight hours and shows it up to four more.
LIFETIME = timedelta(hours=12)
ALERTS = {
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
    props = {key: value for key, value in card.items() if key not in {"seq", "stale_at", "updated_at"}}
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
            activity = JourneyActivity(device=device.token, booking_id=job.target_id,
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
            shown = {"closed": timedelta(), "cancelled": timedelta(hours=1)}.get(stage, timedelta(hours=4))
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
