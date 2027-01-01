"""A coupon is money the platform puts in: the provider, the processor and the tax keep their part."""
from app.modules.checkout.models.checkout import CheckoutOffer, CheckoutQuote

# Something is always charged, so the payment stays a real one.
LEFT_TO_PAY = 100


def with_coupon(price: dict, coupon_minor: int) -> dict:
    off = max(0, min(coupon_minor, price["total_minor"] - LEFT_TO_PAY))
    return {**price, "coupon_minor": off, "total_minor": price["total_minor"] - off, "platform_net_minor": price["platform_net_minor"] - off}


def without_coupon(price: dict) -> dict:
    off = price.get("coupon_minor", 0)
    plain = {key: value for key, value in price.items() if key != "coupon_minor"}
    return {**plain, "total_minor": price["total_minor"] + off, "platform_net_minor": price["platform_net_minor"] + off}


def final_price(quote: CheckoutQuote, offer: CheckoutOffer | None = None) -> dict:
    """What the customer pays. The price of an offer does not know about the coupon of the request."""
    price = offer.details.get("price") if offer else None
    if price is None:
        return quote.price
    off = quote.price.get("coupon_minor", 0)
    return with_coupon(price, off) if off else price
