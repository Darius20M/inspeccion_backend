from datetime import datetime, timedelta

from fastapi import HTTPException

from app.core.config import get_settings
from app.core.security import now
from app.modules.bookings.schedule_rules import MIN_SCHEDULE_LEAD
from app.modules.checkout.models.checkout import Checkout, CheckoutQuote

STATUS = "awaiting_payment"
METHOD = "pay_later"


def enabled(quote: CheckoutQuote) -> bool:
    return (get_settings().app_env != "prod" and get_settings().scheduled_hosted_payment_enabled
            and quote.timing == "scheduled")


def opens_at(quote: CheckoutQuote) -> datetime:
    return quote.starts_at - timedelta(hours=24)


def deadline(quote: CheckoutQuote) -> datetime:
    return quote.starts_at - MIN_SCHEDULE_LEAD


def window_open(quote: CheckoutQuote) -> bool:
    timestamp = now()
    return opens_at(quote) <= timestamp < deadline(quote)


def can_start(quote: CheckoutQuote, checkout: Checkout | None) -> bool:
    return quote.timing == "now" or bool(checkout and checkout.status == STATUS and window_open(quote))


def require_window(quote: CheckoutQuote) -> None:
    if not window_open(quote):
        raise HTTPException(409, detail={"code": "SCHEDULE_PAYMENT_WINDOW_CLOSED"})
