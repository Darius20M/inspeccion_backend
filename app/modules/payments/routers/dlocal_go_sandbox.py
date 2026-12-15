import json
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy import select

from app.api.dependencies import Database
from app.core.security import now
from app.integrations.payments import dlocal_go_sandbox as gateway
from app.modules.auth.repositories.authentication import limit
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.checkout.models.checkout import Checkout
from app.modules.checkout.services.fulfillment import owned_quote
from app.modules.payments.models.payment import DLocalGoSandboxOrder
from app.modules.payments.services import dlocal_go_sandbox as dlocal
from app.modules.payments.services.hosted_checkout import HostedClient
from app.modules.payments.services.routing import require_new_provider
from app.modules.platform.settings import require_module
from app.modules.pricing.services.quote import require_customer
from app.modules.users.models.user import User

router = APIRouter(tags=["dLocal Go Sandbox"])


class OrderView(BaseModel):
    approval_url: str
    amount_minor: int
    return_url: str | None


@router.post("/checkout-quotes/{quote_id}/dlocal-go-sandbox", response_model=OrderView,
             dependencies=[Depends(auth_ip_budget), Depends(require_module("customer_booking"))])
async def start_order(quote_id: UUID, db: Database, identity: CurrentUser, client: HostedClient = "web"):
    actor = await confirm_current_session(db, identity)
    await require_customer(db, actor.id)
    await limit(db, "dlocal_go_start", str(actor.id), 8, 60)
    quote = await owned_quote(db, quote_id, actor.id, lock=True)
    await db.get(User, actor.id, with_for_update=True)
    if await db.get(DLocalGoSandboxOrder, quote.id) is None:
        await require_new_provider(db, dlocal.METHOD)
    order = await dlocal.start(db, quote, client)
    return OrderView(approval_url=order.approval_url, amount_minor=order.amount_minor,
                     return_url=dlocal.app_return_url(client))


@router.get(dlocal.ROUTE.removeprefix("/api/v1") + "/return", include_in_schema=False)
async def return_from_dlocal(
    checkout_id: UUID, db: Database, client: HostedClient = "web", cancelled: bool = False,
):
    target = dlocal.app_return_url(client)
    if not dlocal.configured() or not target or not await db.get(DLocalGoSandboxOrder, checkout_id):
        raise HTTPException(404)
    parameters = {"checkoutId": str(checkout_id), "status": "cancelled" if cancelled else "returned",
                  "method": dlocal.METHOD}
    return RedirectResponse(target + "?" + urlencode(parameters), status_code=303,
                            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@router.post(dlocal.ROUTE.removeprefix("/api/v1") + "/webhook", status_code=204, include_in_schema=False)
async def webhook(request: Request, db: Database):
    if not gateway.credentials():
        raise HTTPException(404)
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > 4096:
            raise HTTPException(413)
    if not gateway.signed(bytes(body), request.headers.get("authorization", "")):
        raise HTTPException(401)
    try:
        event = json.loads(body)
    except (UnicodeDecodeError, ValueError):
        raise HTTPException(400) from None
    order_id = event.get("payment_id") if isinstance(event, dict) else None
    if not isinstance(order_id, str) or len(order_id) > 80:
        return Response(status_code=204)
    order = await db.scalar(select(DLocalGoSandboxOrder).where(DLocalGoSandboxOrder.order_id == order_id)
                            .with_for_update())
    if order and order.release_due_at:
        # A signed notification wakes the release worker. The gateway API, not the event, sets the outcome.
        checkout = await db.get(Checkout, order.quote_id)
        if checkout and checkout.status in {"cancelled", "unfulfilled"}:
            order.release_due_at = now()
    return Response(status_code=204)
