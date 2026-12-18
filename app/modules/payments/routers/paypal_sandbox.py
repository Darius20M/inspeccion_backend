from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel
from sqlalchemy import select

from app.api.dependencies import Database
from app.modules.auth.repositories.authentication import limit
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.checkout.services.cancellation import require_acceptance
from app.modules.checkout.services.fulfillment import owned_quote
from app.modules.payments.models.payment import PayPalSandboxOrder
from app.modules.payments.services import paypal_sandbox
from app.modules.payments.services import dlocal_go_sandbox as dlocal
from app.modules.payments.services.hosted_checkout import HostedClient
from app.modules.payments.services.routing import require_new_provider
from app.modules.platform.settings import require_module
from app.modules.pricing.services.quote import require_customer
from app.modules.users.models.user import User

router = APIRouter(tags=["PayPal Sandbox"])


class PayPalSandboxOrderView(BaseModel):
    approval_url: str
    usd_minor: int
    return_url: str | None = None


@router.post("/checkout-quotes/{quote_id}/paypal-sandbox", response_model=PayPalSandboxOrderView,
             dependencies=[Depends(auth_ip_budget), Depends(require_module("customer_booking"))])
async def start_order(quote_id: UUID, db: Database, identity: CurrentUser, client: HostedClient = "web"):
    actor = await confirm_current_session(db, identity)
    await require_customer(db, actor.id)
    await limit(db, "paypal_sandbox_start", str(actor.id), 8, 60)
    quote = await owned_quote(db, quote_id, actor.id, lock=True)
    require_acceptance(quote)
    await db.get(User, actor.id, with_for_update=True)
    await dlocal.require_idle(db, quote)
    if await db.get(PayPalSandboxOrder, quote_id) is None:
        await require_new_provider(db, paypal_sandbox.METHOD)
    order = await paypal_sandbox.start(db, quote, client)
    return PayPalSandboxOrderView(approval_url=order.approval_url, usd_minor=order.usd_minor,
                                  return_url=paypal_sandbox.app_return_url(client))


@router.get("/payment/paypal-sandbox/return", include_in_schema=False)
async def return_from_paypal(
    db: Database, token: str = "", client: HostedClient = "web", cancelled: bool = False,
):
    if not paypal_sandbox.return_url():
        raise HTTPException(404)
    app_return = paypal_sandbox.app_return_url(client)
    quote_id = None
    if token and token.isascii() and len(token) <= 64:
        quote_id = await db.scalar(select(PayPalSandboxOrder.quote_id).where(PayPalSandboxOrder.order_id == token))
    # The callback navigates the browser. Checkout authorization stays behind the customer session.
    if app_return and (quote_id or cancelled):
        params = {"status": "cancelled" if cancelled else "returned"}
        if quote_id:
            params["checkoutId"] = str(quote_id)
        return RedirectResponse(f"{app_return}?{urlencode(params)}", status_code=303,
                                headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    return HTMLResponse(
        '<!doctype html><html lang="es"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        '<title>CHEQUEALO</title><main><h1>Vuelve a CHEQUEALO</h1>'
        '<p>Abre la aplicación para consultar el estado de tu solicitud.</p></main></html>',
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                 "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"},
    )
