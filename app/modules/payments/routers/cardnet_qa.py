from typing import Literal
from uuid import UUID
from html import escape

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from app.api.dependencies import Database
from app.integrations.payments.cardnet_qa import HOSTED_CHECKOUT
from app.modules.auth.repositories.authentication import limit
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.checkout.services.cancellation import require_acceptance
from app.modules.checkout.services.fulfillment import owned_quote
from app.modules.payments.models.payment import CardnetQAAttempt
from app.modules.payments.services import cardnet_qa as qa
from app.modules.platform.settings import require_module
from app.modules.pricing.services.quote import require_customer

router = APIRouter(tags=["CardNET QA"])


def require_empty_body(request: Request) -> None:
    if request.headers.get("content-length", "0") != "0" or request.headers.get("transfer-encoding"):
        raise HTTPException(422, detail={"code": "CARDNET_QA_BODY_NOT_ALLOWED"})


customer_dependencies = [Depends(auth_ip_budget), Depends(require_module("customer_booking")), Depends(require_empty_body)]


class AttemptView(BaseModel):
    status: Literal["pending", "authorized", "declined", "unverified"]
    launch_url: str | None = None
    response_code: str | None = None


def attempt_view(attempt: CardnetQAAttempt) -> AttemptView:
    origin = qa.public_origin()
    return AttemptView(
        status=attempt.status if qa.is_open(attempt) or attempt.status != "pending" else "unverified",
        launch_url=f"{origin}{qa.ROUTE}/launch/{attempt.id}" if origin and qa.is_open(attempt) else None,
        response_code=attempt.response_code,
    )


@router.post("/checkout-quotes/{quote_id}/cardnet-qa", response_model=AttemptView, dependencies=customer_dependencies)
async def start_cardnet_qa(quote_id: UUID, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    await require_customer(db, actor.id)
    quote = await owned_quote(db, quote_id, actor.id, lock=True)
    require_acceptance(quote)
    await limit(db, "cardnet_qa_start", str(actor.id), 8, 60)
    return attempt_view(await qa.create_attempt(db, quote))


@router.post("/checkout-quotes/{quote_id}/cardnet-qa/check", response_model=AttemptView, dependencies=customer_dependencies)
async def check_cardnet_qa(quote_id: UUID, db: Database, identity: CurrentUser):
    await require_customer(db, identity.user.id)
    await owned_quote(db, quote_id, identity.user.id)
    if not qa.public_origin():
        raise qa.unavailable()
    await limit(db, "cardnet_qa_check", str(identity.user.id), 15, 60)
    attempt = await qa.find_attempt(db, quote_id, lock=True)
    if attempt is None:
        raise HTTPException(404, detail={"code": "CARDNET_QA_ATTEMPT_NOT_FOUND"})
    await qa.verify(attempt)
    return attempt_view(attempt)


def page(title: str, content: str) -> HTMLResponse:
    return HTMLResponse(
        f'<!doctype html><html lang="es"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        f"<title>{title}</title><main><h1>{title}</h1>{content}</main></html>",
        headers={
            "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'none'; form-action https://labservicios.cardnet.com.do; frame-ancestors 'none'; base-uri 'none'",
        },
    )


@router.get("/payment/cardnet-qa/launch/{attempt_id}", include_in_schema=False)
async def launch_cardnet_qa(attempt_id: UUID, db: Database):
    if not qa.public_origin():
        raise HTTPException(404)
    attempt = await db.get(CardnetQAAttempt, attempt_id)
    if attempt is None or not qa.is_open(attempt):
        return page("Sesión de prueba cerrada", "<p>Vuelve a CHEQUEALO para consultar el estado.</p>")
    return page(
        "Preautorización de prueba",
        f'<form action="{HOSTED_CHECKOUT}" method="post"><input type="hidden" name="SESSION" value="{escape(attempt.session_id)}">'
        '<p>Usa una tarjeta ficticia en el formulario de CardNET.</p><button type="submit">Continuar a CardNET QA</button></form>',
    )


@router.api_route("/payment/cardnet-qa/return", methods=["GET", "POST"], include_in_schema=False)
async def return_cardnet_qa():
    # A browser redirect or posted fields never approve an authorization.
    if not qa.public_origin():
        raise HTTPException(404)
    return page("Vuelve a CHEQUEALO", "<p>Cierra esta página y pulsa «Consultar resultado» en la app.</p>")
