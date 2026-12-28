from uuid import UUID

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.checkout.models.checkout import Checkout, CheckoutQuote
from app.modules.checkout.services.fulfillment import active_customer_flow
from app.modules.checkout.services.scheduled_payment import STATUS
from app.modules.inspections.repositories.customer import active_reservations, latest_report, recently_published_reports
from app.modules.inspections.services.care import customer_care_overview
from app.modules.pricing.services.quote import require_customer
from app.roles.socket_tickets import require_socket_session


async def load_snapshot(db: AsyncSession, user_id: UUID, session_id: UUID) -> dict:
    await require_socket_session(db, user_id, session_id)
    await require_customer(db, user_id)
    timestamp = now()
    payment_reminders = await db.execute(select(
        Checkout.id.label("checkout_id"), CheckoutQuote.starts_at,
        CheckoutQuote.details["vehicle_description"].as_string().label("vehicle_description"),
    ).join(CheckoutQuote, CheckoutQuote.id == Checkout.id).where(
        CheckoutQuote.customer_id == user_id, Checkout.status == STATUS,
        Checkout.next_action_at == Checkout.deadline, Checkout.deadline > timestamp,
    ).order_by(CheckoutQuote.starts_at).limit(20))
    return jsonable_encoder({
        "type": "customer_snapshot",
        "flow": await active_customer_flow(db, user_id),
        "reservations": [dict(row) for row in await active_reservations(db, user_id)],
        "published_reports": [dict(row) for row in await recently_published_reports(db, user_id)],
        "latest_report": await latest_report(db, user_id),
        "payment_reminders": [dict(row) for row in payment_reminders.mappings()],
        **await customer_care_overview(db, user_id),
    })
