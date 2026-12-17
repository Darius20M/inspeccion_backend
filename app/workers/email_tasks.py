"""Deliver encrypted auth outbox messages using the configured email transport."""
import asyncio
import sys
from datetime import timedelta
from logging import getLogger

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.security import cipher, now
from app.db.session import get_engine
from app.integrations.email.client import deliver
from app.modules.auth.models.authentication import AuthChallenge, EmailOutbox
from app.modules.auth.services.otp import usable
from app.modules.users.models.user import User  # noqa: F401 - FK metadata


async def send_one(db: AsyncSession) -> bool:
    item = await db.scalar(select(EmailOutbox).where(
        EmailOutbox.encrypted_body.is_not(None), EmailOutbox.next_attempt_at <= now(),
    ).order_by(EmailOutbox.next_attempt_at).limit(1).with_for_update(skip_locked=True))
    if item is None:
        return False
    if item.expires_at <= now():
        item.encrypted_body = None
        return True
    if item.code_hash:
        challenge = await db.get(AuthChallenge, item.challenge_id) if item.challenge_id else None
        if not usable(challenge) or challenge.code_hash != item.code_hash:
            item.encrypted_body = None
            return True
    try:
        body = cipher("mail_encryption_key").decrypt(item.encrypted_body.encode()).decode()
        await run_in_threadpool(deliver, item.recipient, item.subject, body)
    except Exception as error:
        item.attempts += 1
        if item.attempts >= 12:
            item.encrypted_body = None
        item.next_attempt_at = now() + timedelta(seconds=min(2 ** item.attempts, 60))
        getLogger(__name__).warning("Email delivery failed (%s)", type(error).__name__)
    else:
        item.delivered_at = now()
        item.encrypted_body = None
    return True


async def run() -> None:
    engine = get_engine()
    try:
        while True:
            try:
                async with AsyncSession(engine) as db, db.begin():
                    processed = await send_one(db)
            except Exception as error:
                getLogger(__name__).warning("Email outbox unavailable (%s)", type(error).__name__)
                processed = False
            if not processed:
                await asyncio.sleep(2)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    if sys.platform == "win32":
        # Psycopg needs a selector loop on Windows.
        with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
            runner.run(run())
    else:
        asyncio.run(run())
