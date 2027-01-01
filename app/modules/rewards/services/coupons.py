"""Cupones por invitar: el amigo lo usa en su primera inspección y quien invitó, en la próxima."""
from datetime import datetime, timedelta
from secrets import choice
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.security import now
from app.modules.auth.repositories.authentication import audit
from app.modules.checkout.models.checkout import Checkout, CheckoutQuote
from app.modules.notifications.services.push import enqueue_push
from app.modules.payments.models.payment import DLocalGoSandboxOrder, DLocalSavedCardAttempt, Payment, PayPalSandboxOrder
from app.modules.rewards.models.reward import Coupon, Referral, ReferralCode
from app.modules.rewards.schemas.reward import CouponView, InvitedFriend, Invitation
from app.modules.rewards.services.pricing import with_coupon, without_coupon
from app.modules.users.models.user import User

AMOUNT_MINOR = 30_000
MINIMUM_MINOR = 100_000
CURRENCY = "DOP"
YEARLY_LIMIT = 10
LASTS = timedelta(days=90)
# Without letters or numbers that are easy to confuse.
LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
OVER = ("cancelled", "unfulfilled")


def refuse(code: str, status: int = 409) -> HTTPException:
    return HTTPException(status, detail={"code": code})


def first_name(name: str) -> str:
    return name.split()[0] if name.split() else name


async def own_coupons(db: AsyncSession, customer_id: UUID) -> list[CouponView]:
    friend = aliased(User)
    rows = await db.execute(
        select(Coupon, friend.full_name, Checkout.status, Checkout.created_at, CheckoutQuote.details["vehicle_description"].as_string())
        .outerjoin(friend, friend.id == Coupon.friend_id).outerjoin(CheckoutQuote, CheckoutQuote.id == Coupon.quote_id)
        .outerjoin(Checkout, Checkout.id == Coupon.quote_id).where(Coupon.user_id == customer_id).order_by(Coupon.expires_at, Coupon.id))
    timestamp, result = now(), []
    for coupon, name, status, used_at, vehicle in rows:
        used = status is not None and status not in OVER
        result.append(CouponView(
            id=coupon.id, kind=coupon.kind, friend_name=first_name(name) if name else None, amount_minor=coupon.amount_minor, currency=coupon.currency,
            minimum_minor=coupon.minimum_minor, expires_at=coupon.expires_at,
            status="used" if used else "available" if coupon.expires_at > timestamp else "expired",
            used_at=used_at if used else None, vehicle_description=vehicle if used else None))
    return result


async def own_code(db: AsyncSession, user: User) -> str:
    code = await db.scalar(select(ReferralCode.code).where(ReferralCode.user_id == user.id))
    start = "".join(letter for letter in first_name(user.full_name).upper() if letter in LETTERS)[:4]
    while code is None:
        fresh = start + "".join(choice(LETTERS) for _ in range(8 - len(start)))
        await db.execute(insert(ReferralCode).values(user_id=user.id, code=fresh).on_conflict_do_nothing())
        code = await db.scalar(select(ReferralCode.code).where(ReferralCode.user_id == user.id))
    return code


async def earned_this_year(db: AsyncSession, inviter_id: UUID) -> int:
    return int(await db.scalar(select(func.count(Coupon.id)).where(
        Coupon.user_id == inviter_id, Coupon.kind == "friend", func.extract("year", Coupon.created_at) == now().year)) or 0)


async def invitation(db: AsyncSession, customer_id: UUID) -> Invitation:
    user = await db.get_one(User, customer_id)
    rows = (await db.execute(
        select(User.full_name, Referral, Coupon.id).join(Referral, Referral.friend_id == User.id)
        .outerjoin(Coupon, (Coupon.user_id == customer_id) & (Coupon.friend_id == Referral.friend_id) & (Coupon.kind == "friend"))
        .where(Referral.inviter_id == customer_id).order_by(Referral.created_at.desc()).limit(50))).all()
    return Invitation(code=await own_code(db, user), amount_minor=AMOUNT_MINOR, currency=CURRENCY, yearly_limit=YEARLY_LIMIT,
                      earned_this_year=await earned_this_year(db, customer_id),
                      friends=[InvitedFriend(name=name, joined_at=row.created_at, completed_at=row.completed_at, earned=coupon is not None)
                               for name, row, coupon in rows])


def give(db: AsyncSession, user_id: UUID, kind: str, friend_id: UUID) -> Coupon:
    timestamp = now()
    coupon = Coupon(user_id=user_id, kind=kind, friend_id=friend_id, amount_minor=AMOUNT_MINOR, currency=CURRENCY, minimum_minor=MINIMUM_MINOR,
                    created_at=timestamp, expires_at=timestamp + LASTS)
    db.add(coupon)
    return coupon


async def add_code(db: AsyncSession, customer_id: UUID, code: str) -> None:
    """A friend's code works once, for somebody who has not had an inspection yet."""
    await db.get(User, customer_id, with_for_update=True)
    inviter = (await db.execute(select(User.id, User.active).join(ReferralCode, ReferralCode.user_id == User.id)
                                .where(ReferralCode.code == code))).one_or_none()
    if inviter is None or not inviter.active:
        raise refuse("COUPON_CODE_UNKNOWN", 404)
    if inviter.id == customer_id:
        raise refuse("COUPON_CODE_OWN")
    if await db.get(Referral, customer_id):
        raise refuse("COUPON_CODE_USED")
    if await db.scalar(select(Payment.checkout_id).join(CheckoutQuote, CheckoutQuote.id == Payment.checkout_id).where(
            CheckoutQuote.customer_id == customer_id, Payment.status.in_(("captured", "refunded"))).limit(1)):
        raise refuse("COUPON_FIRST_ONLY")
    # Two people cannot invite each other.
    if await db.scalar(select(Referral.friend_id).where(Referral.friend_id == inviter.id, Referral.inviter_id == customer_id)):
        raise refuse("COUPON_CODE_OWN")
    db.add(Referral(friend_id=customer_id, inviter_id=inviter.id, created_at=now()))
    give(db, customer_id, "welcome", inviter.id)
    await db.flush()
    audit(db, "referral_code_used", customer_id, inviter.id)


async def usable(db: AsyncSession, coupon: Coupon | None, quote: CheckoutQuote) -> bool:
    if coupon is None or coupon.user_id != quote.customer_id or coupon.expires_at <= now() or coupon.currency != quote.price["currency"]:
        return False
    if without_coupon(quote.price)["total_minor"] < coupon.minimum_minor:
        return False
    if coupon.quote_id in (None, quote.id):
        return True
    previous = await db.get(Checkout, coupon.quote_id)
    return previous is None or previous.status in OVER


async def apply_coupon(db: AsyncSession, quote: CheckoutQuote, coupon_id: UUID | None) -> None:
    """The quote is already locked. Once a payment started, its amount no longer changes."""
    if quote.expires_at <= now():
        raise refuse("CHECKOUT_QUOTE_EXPIRED")
    for started in (Checkout, PayPalSandboxOrder, DLocalGoSandboxOrder, DLocalSavedCardAttempt):
        if await db.get(started, quote.id):
            raise refuse("COUPON_PAYMENT_STARTED")
    for previous in await db.scalars(select(Coupon).where(Coupon.quote_id == quote.id).with_for_update()):
        previous.quote_id = None
    await db.flush()
    quote.price = without_coupon(quote.price)
    if coupon_id is None:
        return
    coupon = await db.get(Coupon, coupon_id, with_for_update=True)
    if not await usable(db, coupon, quote):
        raise refuse("COUPON_UNAVAILABLE")
    coupon.quote_id = quote.id
    quote.price = with_coupon(quote.price, coupon.amount_minor)


async def require_coupon(db: AsyncSession, quote: CheckoutQuote) -> None:
    """Right before paying: the same coupon may have gone to another request meanwhile."""
    if not quote.price.get("coupon_minor"):
        return
    coupon = await db.scalar(select(Coupon).where(Coupon.quote_id == quote.id).with_for_update())
    if not await usable(db, coupon, quote):
        raise refuse("COUPON_UNAVAILABLE")


async def booking_coupon(db: AsyncSession, request_id: UUID) -> int:
    """What a coupon takes off the price of an appointment."""
    return int(await db.scalar(select(CheckoutQuote.price["coupon_minor"].as_integer()).join(Checkout, Checkout.id == CheckoutQuote.id)
                               .where(Checkout.request_id == request_id)) or 0)


async def reward_inviter(db: AsyncSession, customer_id: UUID, completed_at: datetime) -> None:
    """The first report of a friend gives a coupon to whoever invited, up to a number each year."""
    referral = await db.get(Referral, customer_id, with_for_update=True)
    if referral is None or referral.completed_at is not None:
        return
    referral.completed_at = completed_at
    # Two friends finishing at once are counted one after the other.
    inviter = await db.get(User, referral.inviter_id, with_for_update=True)
    if inviter is None or not inviter.active or await earned_this_year(db, inviter.id) >= YEARLY_LIMIT:
        return
    coupon = give(db, inviter.id, "friend", customer_id)
    await db.flush()
    await enqueue_push(db, {inviter.id}, "coupon_earned", coupon.id)
