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
from app.modules.auth.models.authentication import AuthSession
from app.modules.auth.services.authentication import active_session
from app.modules.checkout.models.checkout import CheckoutOffer
from app.modules.notifications.models.push import PushDelivery, PushDevice
from app.modules.notifications.services.push import COPY
from app.modules.users.models.user import User

BASE = "https://exp.host/--/api/v2/push/"


async def deliver_one(db: AsyncSession, client: httpx.AsyncClient) -> bool:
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
    if job.ticket is None:
        if job.expires_at <= timestamp:
            job.next_attempt = None
            return True
        if job.kind in {"offer", "scheduled_offer", "company_offer"}:
            offer = await db.get(CheckoutOffer, UUID(job.event_key.split(":", 1)[1]))
            if offer is None or offer.status != "offered" or not offer.expires_at or offer.expires_at <= timestamp:
                job.next_attempt = None
                return True

    job.attempts += 1
    try:
        if job.ticket:
            response = await client.post(BASE + "getReceipts", json={"ids": [job.ticket]})
            response.raise_for_status()
            result = response.json().get("data", {}).get(job.ticket)
        else:
            title, body = COPY[job.kind]
            response = await client.post(BASE + "send", json={
                "to": job.token, "title": title, "body": body, "sound": "default", "channelId": "citas",
                "ttl": max(1, int((job.expires_at - timestamp).total_seconds())),
                "priority": "high" if job.kind in {"offer", "scheduled_offer", "company_offer"} else "default",
                "data": {"kind": job.kind, "target": str(job.target_id), "recipient": str(job.user_id)},
            })
            response.raise_for_status()
            result = response.json().get("data")
    except (httpx.HTTPError, ValueError):
        result = None
    if not isinstance(result, dict):
        job.next_attempt = timestamp + timedelta(seconds=min(900, 15 * 2 ** job.attempts)) if job.attempts < 8 else None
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
            job.next_attempt = timestamp + timedelta(seconds=min(900, 15 * 2 ** job.attempts))
        else:
            job.next_attempt = None
    return True


async def run() -> None:
    settings = get_settings()
    if not settings.expo_push_enabled:
        return
    headers = {"Authorization": "Bearer " + settings.expo_push_access_token.get_secret_value()} if settings.expo_push_access_token else {}
    async with httpx.AsyncClient(headers=headers, timeout=8) as client:
        while True:
            try:
                async with AsyncSession(get_engine()) as db, db.begin():
                    handled = await deliver_one(db, client)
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
