from typing import Literal

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.modules.auth.schemas.authentication import Input
from app.modules.checkout.models.checkout import CheckoutQuote
from app.modules.payments.services import dlocal_go_sandbox as dlocal, paypal_sandbox as paypal
from app.modules.platform.settings import setting

KEY = "payment:routing"


class PaymentRouting(Input):
    primary_card: Literal["simulated", "dlocal_go_sandbox"] = "simulated"
    dlocal_go_enabled: bool = True
    paypal_enabled: bool = True


async def read_routing(db: AsyncSession) -> PaymentRouting:
    return PaymentRouting.model_validate(await setting(db, KEY))


def hosted_methods(quote: CheckoutQuote, policy: PaymentRouting) -> list[str]:
    return [method for method, permitted in ((dlocal.METHOD, policy.dlocal_go_enabled and dlocal.available(quote)),
                                              (paypal.METHOD, policy.paypal_enabled and paypal.available(quote))) if permitted]


def configured_providers() -> dict[str, bool]:
    settings = get_settings()
    return {
        "simulated": settings.app_env != "prod" and settings.payment_simulation_enabled,
        dlocal.METHOD: dlocal.configured(),
        paypal.METHOD: bool(paypal.return_url() and settings.paypal_sandbox_dop_per_usd),
    }


async def require_new_provider(db: AsyncSession, method: str) -> None:
    routing = await read_routing(db)
    if (method == dlocal.METHOD and not routing.dlocal_go_enabled) or (method == paypal.METHOD and not routing.paypal_enabled):
        raise HTTPException(409, detail={"code": "PAYMENT_METHOD_DISABLED"})
