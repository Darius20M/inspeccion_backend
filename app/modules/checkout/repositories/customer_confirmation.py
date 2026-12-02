from uuid import UUID

from sqlalchemy import select

from app.modules.checkout.models.checkout import Checkout, CheckoutOffer


def awaiting_customer_confirmation(request_id):
    return select(Checkout.id).where(
        Checkout.request_id == request_id, Checkout.status == "awaiting_customer",
    ).exists()


def accepted_offer(checkout_id: UUID):
    return select(CheckoutOffer).where(CheckoutOffer.checkout_id == checkout_id, CheckoutOffer.status == "accepted")
