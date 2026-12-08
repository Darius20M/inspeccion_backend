from uuid import UUID

from fastapi.encoders import jsonable_encoder
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.checkout.services.fulfillment import active_customer_flow
from app.modules.inspections.repositories.customer import active_reservations, recently_published_reports
from app.modules.pricing.services.quote import require_customer
from app.roles.socket_tickets import require_socket_session


async def load_snapshot(db: AsyncSession, user_id: UUID, session_id: UUID) -> dict:
    await require_socket_session(db, user_id, session_id)
    await require_customer(db, user_id)
    return jsonable_encoder({
        "type": "customer_snapshot",
        "flow": await active_customer_flow(db, user_id),
        "reservations": [dict(row) for row in await active_reservations(db, user_id)],
        "published_reports": [dict(row) for row in await recently_published_reports(db, user_id)],
    })
