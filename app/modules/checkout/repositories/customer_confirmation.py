from sqlalchemy import select

from app.modules.checkout.models.checkout import Checkout


def awaiting_customer_confirmation(request_id):
    return select(Checkout.id).where(
        Checkout.request_id == request_id, Checkout.status == "awaiting_customer",
    ).exists()
