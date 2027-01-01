"""Generate submitted inspection reports, clean temporary R2 uploads and queue care reminders."""
import asyncio
from logging import getLogger

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_engine
from app.modules.bookings.services.visit import send_visit_reminders
from app.modules.inspections.services.care import send_care_reminders
from app.modules.inspections.services.report import render_pending_report
from app.modules.storage.services.evidence import clean_evidence
from app.modules.wallet.services.cards import deliver_wallet_pass, refresh_wallet_pass


async def run() -> None:
    engine = get_engine()
    try:
        while True:
            worked = False
            for task in (render_pending_report, clean_evidence, send_care_reminders, send_visit_reminders,
                         refresh_wallet_pass, deliver_wallet_pass):
                try:
                    async with AsyncSession(engine) as db, db.begin():
                        worked = await task(db) or worked
                except SQLAlchemyError as error:
                    getLogger(__name__).warning("Inspection worker database operation failed (%s)", type(error).__name__)
            if not worked:
                await asyncio.sleep(5)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(run())
