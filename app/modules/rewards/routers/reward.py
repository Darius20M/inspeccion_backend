from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends

from app.api.dependencies import Database
from app.modules.auth.repositories.authentication import limit
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.checkout.models.checkout import CheckoutPolicy
from app.modules.checkout.routers.checkout import checkout_quote_response
from app.modules.checkout.schemas.checkout import CheckoutQuoteView
from app.modules.checkout.services.fulfillment import owned_quote
from app.modules.customers.routers.customer import Reader, Writer
from app.modules.inspections.models.inspection import Inspection
from app.modules.inspections.services.care import customer_inspection
from app.modules.rewards.schemas.reward import AskingPriceInput, CodeInput, CouponView, Invitation, QuoteCouponInput, TipInput, TipView, VehicleMarket
from app.modules.rewards.services import coupons, market, tips

router = APIRouter(tags=["rewards"], dependencies=[Depends(auth_ip_budget)])


async def own_report(inspection_id: UUID, db: Database, identity: CurrentUser) -> Inspection:
    return await customer_inspection(db, inspection_id, identity.user.id)


OwnReport = Annotated[Inspection, Depends(own_report)]


@router.get("/me/coupons", response_model=list[CouponView])
async def own_coupons(db: Database, customer: Reader):
    return await coupons.own_coupons(db, customer)


@router.post("/me/coupons", response_model=list[CouponView])
async def add_coupon_code(data: CodeInput, db: Database, customer: Writer):
    await limit(db, "coupon_code", str(customer), 10, 900)
    await coupons.add_code(db, customer, data.code)
    return await coupons.own_coupons(db, customer)


@router.get("/me/invitation", response_model=Invitation)
async def own_invitation(db: Database, customer: Reader):
    return await coupons.invitation(db, customer)


@router.put("/checkout-quotes/{checkout_id}/coupon", response_model=CheckoutQuoteView)
async def choose_coupon(checkout_id: UUID, data: QuoteCouponInput, db: Database, customer: Writer):
    quote = await owned_quote(db, checkout_id, customer, lock=True)
    await coupons.apply_coupon(db, quote, data.coupon_id)
    await db.flush()
    return await checkout_quote_response(db, quote, (await db.get_one(CheckoutPolicy, quote.policy_id)).version)


@router.get("/bookings/{booking_id}/tip", response_model=TipView)
async def read_tip(booking_id: UUID, db: Database, customer: Reader):
    return await tips.read_tip(db, booking_id, customer)


@router.put("/bookings/{booking_id}/tip", response_model=TipView)
async def leave_tip(booking_id: UUID, data: TipInput, db: Database, customer: Writer):
    return await tips.leave_tip(db, booking_id, customer, data.amount_minor)


@router.get("/inspections/{inspection_id}/vehicle-market", response_model=VehicleMarket)
async def read_vehicle_market(inspection: OwnReport, db: Database):
    return await market.vehicle_market(db, inspection)


@router.put("/inspections/{inspection_id}/vehicle-market", response_model=VehicleMarket)
async def save_asking_price(inspection: OwnReport, data: AskingPriceInput, db: Database, identity: CurrentUser):
    await confirm_current_session(db, identity)
    await market.save_asking(db, inspection, data.asking_minor)
    return await market.vehicle_market(db, inspection)
