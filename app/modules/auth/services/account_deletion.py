"""Customer self-service account deletion.

Bookings, payments, reports and audit rows reference the user, so the account
is anonymised instead of removed: personal data, credentials, devices, saved
cards and live share links go away; the history keeps a nameless user id.
"""
from secrets import token_urlsafe

from fastapi import HTTPException
from sqlalchemy import delete, exists, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AuthRejected
from app.core.security import check_password, hash_password, now
from app.modules.auth.models.social import SocialIdentity
from app.modules.auth.repositories.authentication import audit, close_challenges, limit, revoke
from app.modules.auth.services.authentication import Principal, confirm_current_session
from app.modules.auth.services.otp import security_notice
from app.modules.bookings.models.booking import Booking
from app.modules.checkout.models.checkout import Checkout, CheckoutQuote
from app.modules.customers.models.customer import CustomerAlertSettings, CustomerFavorite, CustomerTaxProfile, HelpCase, Invoice
from app.modules.inspections.models.care import InspectionCarePlan, InspectionReportShare
from app.modules.inspections.models.inspection import Inspection
from app.modules.memberships.models.membership import CompanyMembership
from app.modules.notifications.models.push import PushDevice
from app.modules.payments.models.payment import CustomerTestCard, DLocalSavedCard, Payment
from app.modules.pricing.models.rate import Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.rewards.models.reward import Coupon, ReferralCode
from app.modules.users.models.user import CustomerProfile, UserRole
from app.modules.wallet.models.wallet import WalletPass
from app.modules.workshops.models.workshop import WorkshopMessage, WorkshopMessagePhoto, WorkshopQuote, WorkshopRequest, WorkshopWatch

OPEN_CHECKOUTS = ("searching", "awaiting_payment", "awaiting_assignment", "awaiting_customer")
OPEN_REQUESTS = ("collecting", "awaiting_assignment")


def blocked(code: str) -> HTTPException:
    return HTTPException(409, detail={"code": code})


async def delete_customer_account(db: AsyncSession, identity: Principal, password: str) -> None:
    user = await confirm_current_session(db, identity)
    await limit(db, "account_delete_user", str(user.id), 5, 900)
    if not await check_password(password, user.password_hash):
        raise AuthRejected(401, "INVALID_CREDENTIALS")

    roles = set(await db.scalars(select(UserRole.role).where(UserRole.user_id == user.id)))
    if roles - {"CUSTOMER"}:
        raise blocked("ACCOUNT_DELETE_NOT_CUSTOMER")
    if await db.scalar(select(exists().where(CompanyMembership.user_id == user.id, CompanyMembership.role == "OWNER"))):
        raise blocked("ACCOUNT_DELETE_COMPANY_OWNER")

    open_checkout = exists().where(
        CheckoutQuote.customer_id == user.id, Checkout.id == CheckoutQuote.id, Checkout.status.in_(OPEN_CHECKOUTS))
    held_payment = exists().where(
        CheckoutQuote.customer_id == user.id, Payment.checkout_id == CheckoutQuote.id, Payment.status == "authorized")
    open_request = exists().where(
        Quote.customer_id == user.id, InspectionRequest.quote_id == Quote.id, InspectionRequest.status.in_(OPEN_REQUESTS))
    pending_inspection = select(Booking.id).join(InspectionRequest, InspectionRequest.id == Booking.request_id).join(
        Quote, Quote.id == InspectionRequest.quote_id,
    ).outerjoin(Inspection, Inspection.booking_id == Booking.id).where(
        Quote.customer_id == user.id, InspectionRequest.status == "confirmed",
        Inspection.id.is_(None) | (Inspection.status != "submitted"),
    ).exists()
    if await db.scalar(select(open_checkout | held_payment | open_request | pending_inspection)):
        raise blocked("ACCOUNT_HAS_ACTIVE_BOOKING")

    # Tell the owner while we still have their address.
    security_notice(db, user, "Eliminaste tu cuenta de CHEQUEAO. Si no fuiste tú, responde a este correo.")
    await revoke(db, user.id)
    await close_challenges(db, user.id)
    for model, column in ((PushDevice, PushDevice.user_id), (SocialIdentity, SocialIdentity.user_id),
                          (CustomerProfile, CustomerProfile.user_id), (CustomerTestCard, CustomerTestCard.customer_id),
                          (DLocalSavedCard, DLocalSavedCard.customer_id), (CompanyMembership, CompanyMembership.user_id),
                          (WorkshopWatch, WorkshopWatch.user_id), (CustomerAlertSettings, CustomerAlertSettings.user_id),
                          (CustomerFavorite, CustomerFavorite.user_id), (CustomerTaxProfile, CustomerTaxProfile.user_id),
                          (HelpCase, HelpCase.customer_id), (Coupon, Coupon.user_id), (ReferralCode, ReferralCode.user_id)):
        await db.execute(delete(model).where(column == user.id))
    # An issued invoice is a fiscal record and stays; one still waiting does not.
    await db.execute(delete(Invoice).where(Invoice.customer_id == user.id, Invoice.number.is_(None)))
    await db.execute(update(InspectionReportShare).where(
        InspectionReportShare.created_by == user.id, InspectionReportShare.revoked_at.is_(None),
    ).values(revoked_at=now()))
    # Without the last check, the worker empties the card in the phones right away.
    await db.execute(update(WalletPass).where(
        WalletPass.owner_id == user.id, WalletPass.kind == "vehicle", WalletPass.revoked_at.is_(None),
    ).values(revoked_at=now(), checked_at=None))
    await db.execute(update(InspectionCarePlan).where(InspectionCarePlan.inspection_id.in_(
        select(Inspection.id).join(Booking, Booking.id == Inspection.booking_id)
        .join(InspectionRequest, InspectionRequest.id == Booking.request_id)
        .join(Quote, Quote.id == InspectionRequest.quote_id).where(Quote.customer_id == user.id),
    )).values(reminders=False))

    await db.execute(update(WorkshopRequest).where(
        WorkshopRequest.customer_id == user.id, WorkshopRequest.status.in_(("open", "booked")),
    ).values(status="cancelled"))
    await db.execute(delete(WorkshopMessagePhoto).where(WorkshopMessagePhoto.message_id.in_(
        select(WorkshopMessage.id).join(WorkshopQuote, WorkshopQuote.id == WorkshopMessage.quote_id)
        .join(WorkshopRequest, WorkshopRequest.id == WorkshopQuote.request_id)
        .where(WorkshopRequest.customer_id == user.id, WorkshopMessage.from_customer))))

    user.full_name = "Cuenta eliminada"
    user.email = f"deleted-{user.id.hex}@deleted.chequeao.invalid"
    user.phone = None
    user.password_hash = await hash_password(token_urlsafe(48))
    user.email_verified_at = None
    user.mfa_method = None
    user.totp_secret = None
    user.totp_last_step = None
    user.active = False
    audit(db, "account_deleted", user.id)
