import asyncio
import sys

from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from alembic import context
from app.core.config import get_settings
from app.db.base import Base

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
from app.modules.auth.models import authentication, legal, social  # noqa: F401
from app.modules.availability.models import availability  # noqa: F401
from app.modules.bookings.models import booking, journey, reschedule, scheduled, support_case, visit  # noqa: F401
from app.modules.calendar.models import calendar_block  # noqa: F401
from app.modules.catalog.models import service_type  # noqa: F401
from app.modules.centers.models import center  # noqa: F401
from app.modules.checkout.models import checkout  # noqa: F401
from app.modules.companies.models import company, team_pay, workspace  # noqa: F401
from app.modules.dispatch.models import invitation  # noqa: F401
from app.modules.eligibility.models import coverage  # noqa: F401
from app.modules.evaluators.models import evaluator, notification  # noqa: F401
from app.modules.inspections.models import care, inspection, rating, report  # noqa: F401
from app.modules.ledger.models import entry  # noqa: F401
from app.modules.markets.models import market  # noqa: F401
from app.modules.memberships.models import membership  # noqa: F401
from app.modules.notifications.models import push  # noqa: F401
from app.modules.payments.models import payment, withdrawal  # noqa: F401
from app.modules.platform import settings as platform_settings  # noqa: F401
from app.modules.pricing.models import rate  # noqa: F401
from app.modules.proposals.models import proposal  # noqa: F401
from app.modules.providers.models import provider  # noqa: F401
from app.modules.platform import models as platform_models  # noqa: F401
from app.modules.requests.models import (
    independent,  # noqa: F401
    inspection_request,  # noqa: F401
)
from app.modules.rewards.models import reward  # noqa: F401
from app.modules.storage.models import evidence, private_image  # noqa: F401
from app.modules.users.models import user  # noqa: F401
from app.modules.vehicles.models import intelligence, vehicle  # noqa: F401
from app.modules.customers.models import customer  # noqa: F401
from app.modules.wallet.models import wallet  # noqa: F401
from app.modules.workshops.models import workshop  # noqa: F401
from app.roles.evaluator import models as evaluator_realtime  # noqa: F401

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=get_settings().database_url,
        target_metadata=target_metadata,
        literal_binds=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_async_engine(
        get_settings().database_url, poolclass=NullPool, hide_parameters=True,
    )
    try:
        async with engine.connect() as connection:
            await connection.run_sync(run_migrations)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
