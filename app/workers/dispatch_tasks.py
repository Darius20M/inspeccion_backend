"""Advance checkout offers and scheduled marketplace proposals."""
import asyncio
import sys
from logging import getLogger

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import delete

from app.db.session import get_engine
from app.core.security import now
from app.modules.bookings.services.journey import purge_stale_positions
from app.modules.bookings.services.presence import purge_expired_presence
from app.modules.checkout.services.fulfillment import prepare_round, purge_expired_quote_addresses, run_round
from app.modules.companies.services.alerts import alert_late_visits, send_daily_summaries
from app.modules.dispatch.services.invitation import run_dispatch_round
from app.modules.payments.models.payment import DLocalCardSetup
from app.modules.payments.services.cardnet_qa import expire_sessions
from app.modules.payments.services.dlocal_go_sandbox import reconcile_abandoned
from app.modules.payments.services.dlocal_saved_payment import reconcile_expired_attempt
from app.modules.payments.services.payment import process_dlocal_release, process_paypal_release


async def run() -> None:
    engine = get_engine()
    loop = asyncio.get_running_loop()
    next_cleanup = 0.0
    try:
        while True:
            try:
                if loop.time() >= next_cleanup:
                    async with AsyncSession(engine) as db, db.begin():
                        await purge_stale_positions(db)
                        await purge_expired_presence(db)
                        await purge_expired_quote_addresses(db)
                        await expire_sessions(db)
                        await db.execute(delete(DLocalCardSetup).where(DLocalCardSetup.expires_at <= now()))
                    async with AsyncSession(engine) as db, db.begin():
                        await alert_late_visits(db)
                        await send_daily_summaries(db)
                    next_cleanup = loop.time() + 30
                async with AsyncSession(engine) as db:
                    prepared = await prepare_round(db)
                processed_checkout = False
                if prepared is not None:
                    async with AsyncSession(engine) as db, db.begin():
                        processed_checkout = await run_round(db, prepared)
                async with AsyncSession(engine) as db, db.begin():
                    processed_proposal = await run_dispatch_round(db)
                async with AsyncSession(engine) as db, db.begin():
                    await process_paypal_release(db)
                async with AsyncSession(engine) as db, db.begin():
                    await process_dlocal_release(db)
                async with AsyncSession(engine) as db, db.begin():
                    await reconcile_expired_attempt(db)
                async with AsyncSession(engine) as db, db.begin():
                    await reconcile_abandoned(db)
                processed = processed_checkout or processed_proposal
            except SQLAlchemyError as error:
                getLogger(__name__).warning("Dispatch unavailable (%s)", type(error).__name__)
                processed = False
            if not processed:
                await asyncio.sleep(5)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(run())
