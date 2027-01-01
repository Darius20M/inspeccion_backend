from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Database
from app.core.config import get_settings
from app.core.security import now
from app.integrations.payments import client as simulation
from app.modules.auth.repositories.authentication import limit
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.repositories.authentication import audit
from app.modules.auth.services.authorization import CurrentUser, PlatformAdmin, auth_ip_budget
from app.modules.bookings.services.presence import nearby_centers, nearby_presence
from app.modules.bookings.models.booking import Booking
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.catalog.models.service_type import ServiceType, VehicleClass
from app.modules.markets.models.market import Market
from app.modules.catalog.routers.service_type import PageLimit
from app.modules.checkout.models.checkout import Checkout, CheckoutOffer, CheckoutQuote
from app.modules.checkout.repositories.activity_vehicles import checkout_vehicle
from app.modules.checkout.schemas.checkout import (
    Acceptance, CancellationAcceptance, CancellationPreview, CheckoutCancellation, CheckoutInput, CheckoutQuoteView, CheckoutView, Confirmation, GuidedSearchInput, GuidedSearchView, 
    ActivityCheckoutDetailView, ActivityCheckoutView, PendingCheckoutView, ProposalCheckoutInput, Rules, SearchInput, TechnicianCapabilities,
    ProviderSlotsInput, ProviderSlotsView, ScheduledCheckoutOfferView, ScheduledCheckoutView,
)
from app.modules.checkout.services import alternatives, appointments, cancellation, cancellation_review, fulfillment, policy, provider_slots, scheduled_payment, search
from app.modules.checkout.services.proposal import preview_proposal
from app.modules.payments.services.test_cards import list_methods
from app.modules.payments.services.cardnet_qa import available as cardnet_qa_available
from app.modules.payments.services.paypal_sandbox import METHOD as PAYPAL_SANDBOX_METHOD, available as paypal_sandbox_available
from app.modules.payments.services import dlocal_cards, dlocal_go_sandbox as dlocal
from app.modules.payments.models.payment import Payment
from app.modules.payments.services import payment as payments
from app.modules.payments.services.routing import hosted_methods, read_routing
from app.modules.notifications.services.push import customer_booking_push, enqueue_push
from app.modules.pricing.schemas.rate import Modality
from app.modules.pricing.services.quote import require_customer
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.schemas.inspection_request import CancelRequest
from app.modules.vehicles.models.vehicle import VehicleModel
from app.modules.vehicles.services.catalog_photos import photo_url

from app.modules.platform.settings import ensure_module, require_module
router = APIRouter(tags=["checkout"], dependencies=[Depends(auth_ip_budget)])
POLICY = "/admin/checkout-policies/{market_id}/{service_id}/{vehicle_id}/{modality}"


@router.put(POLICY)
async def publish_policy(
    market_id: UUID, service_id: UUID, vehicle_id: UUID, modality: Modality, data: Rules,
    db: Database, identity: PlatformAdmin,
):
    actor = await confirm_current_session(db, identity)
    return policy.policy_view(await policy.publish(db, market_id, service_id, vehicle_id, modality, data, actor.id))


@router.get(POLICY)
async def read_policy(market_id: UUID, service_id: UUID, vehicle_id: UUID, modality: Modality,
                      db: Database, identity: PlatformAdmin):
    row = await policy.current_policy(db, market_id, service_id, vehicle_id, modality)
    if row is None:
        raise HTTPException(404, detail={"code": "CHECKOUT_POLICY_NOT_FOUND"})
    return policy.policy_view(row)


@router.put("/admin/providers/{provider_id}/dispatch-profile")
async def write_profile(provider_id: UUID, data: TechnicianCapabilities, db: Database, identity: PlatformAdmin):
    actor = await confirm_current_session(db, identity)
    return await policy.update_profile(db, provider_id, data.capabilities, actor.id)


@router.put("/admin/evaluators/{evaluator_id}/checkout-capabilities")
async def write_technician_capabilities(
    evaluator_id: UUID, data: TechnicianCapabilities, db: Database, identity: PlatformAdmin,
):
    actor = await confirm_current_session(db, identity)
    return await policy.update_technician(db, evaluator_id, data.capabilities, actor.id)


@router.post("/checkout-options", dependencies=[Depends(require_module("customer_booking"))])
async def find_checkout_options(data: SearchInput, db: Database, identity: CurrentUser):
    _, rules, _, matches = await search.search(db, identity.user.id, data)
    return [search.match_view(match, search.price_match(rules, data, match, automatic=False, extras=set()))
            for match in matches]


@router.post("/checkout-base-estimate", dependencies=[Depends(require_module("customer_booking"))])
async def base_estimate(data: GuidedSearchInput, db: Database, identity: CurrentUser):
    await require_customer(db, identity.user.id)
    market = await db.get(Market, data.market_id)
    service = await db.get(ServiceType, data.service_type_id)
    vehicle = await db.get(VehicleClass, data.vehicle_class_id)
    if not all(entry and entry.active for entry in (market, service, vehicle)):
        raise HTTPException(404, detail={"code": "CHECKOUT_CATALOG_NOT_FOUND"})
    current = await policy.current_policy(db, market.id, service.id, vehicle.id, data.modality)
    base = current.rules["base_minor"] if current else None
    if base is None and (market.name, market.currency, service.code, vehicle.code, data.modality) == (
        "Santo Domingo", "DOP", "precompra", "suv", "home",
    ):
        base = get_settings().santo_domingo_home_suv_base_minor
    return {"base_minor": base, "currency": market.currency}


@router.post("/checkout-search", response_model=GuidedSearchView, dependencies=[Depends(require_module("customer_booking"))])
async def find_checkout_alternatives(data: GuidedSearchInput, db: Database, identity: CurrentUser):
    return await alternatives.guided_search(db, identity.user.id, data)


@router.post("/providers/{provider_id}/checkout-slots", response_model=ProviderSlotsView,
             dependencies=[Depends(require_module("customer_booking"))])
async def list_provider_slots(provider_id: UUID, data: ProviderSlotsInput, db: Database, identity: CurrentUser):
    return await provider_slots.available_slots(db, identity.user.id, provider_id, data)


async def checkout_quote_response(db: AsyncSession, quote: CheckoutQuote, version: int) -> CheckoutQuoteView:
    result = fulfillment.quote_view(quote, version)
    routing = await read_routing(db)
    result.scheduled_payment_available = scheduled_payment.enabled(quote) and bool(hosted_methods(quote, routing))
    result.cardnet_qa_available = cardnet_qa_available(quote) and not result.scheduled_payment_available
    result.paypal_sandbox_available = quote.timing == "now" and routing.paypal_enabled and paypal_sandbox_available(quote)
    result.dlocal_go_sandbox_available = quote.timing == "now" and routing.dlocal_go_enabled and dlocal.available(quote)
    result.simulated_payment_available = simulation.available(timing=quote.timing)
    if result.dlocal_go_sandbox_available and (routing.primary_card == dlocal.METHOD or not result.simulated_payment_available):
        result.primary_card_provider = dlocal.METHOD
    return result


@router.post("/checkout-quotes", status_code=201, response_model=CheckoutQuoteView, dependencies=[Depends(require_module("customer_booking"))])
async def preview_checkout(data: CheckoutInput, db: Database, identity: CurrentUser):
    quote, version = await search.preview(db, identity.user.id, data)
    return await checkout_quote_response(db, quote, version)


@router.post("/checkout-quotes/{checkout_id}/confirm", status_code=201, response_model=CheckoutView, dependencies=[Depends(require_module("customer_booking"))])
async def confirm_checkout(checkout_id: UUID, data: Confirmation, response: Response, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    await require_customer(db, actor.id)
    if data.payment_method == dlocal.METHOD:
        await limit(db, "dlocal_go_confirm", str(actor.id), 15, 60)
    elif data.payment_method == PAYPAL_SANDBOX_METHOD:
        await limit(db, "paypal_sandbox_confirm", str(actor.id), 15, 60)
    result, created = await fulfillment.confirm(db, checkout_id, actor.id, data.payment_method,
                                                meeting_address=data.meeting_address)
    if not created:
        response.status_code = 200
    return result


@router.put("/checkout-quotes/{checkout_id}/cancellation-acceptance", status_code=204)
async def accept_cancellation_terms(checkout_id: UUID, data: CancellationAcceptance, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    quote = await fulfillment.owned_quote(db, checkout_id, actor.id, lock=True)
    if quote.policy_id != data.policy_id:
        raise HTTPException(409, detail={"code": "CANCELLATION_POLICY_CHANGED"})
    if cancellation.accepted(quote):
        return
    if not cancellation.terms_for_quote(quote) or quote.expires_at <= now() or await db.get(Checkout, checkout_id):
        raise HTTPException(409, detail={"code": "CANCELLATION_POLICY_CHANGED"})
    quote.details = {**quote.details, "cancellation_acceptance": {"policy_id": str(quote.policy_id), "at": now().isoformat()}}
    audit(db, "cancellation_policy_accepted", actor.id, checkout_id)


@router.get("/checkouts/{checkout_id}", response_model=CheckoutView)
async def get_checkout(checkout_id: UUID, db: Database, identity: CurrentUser):
    quote = await fulfillment.owned_quote(db, checkout_id, identity.user.id)
    checkout = await db.scalar(select(Checkout).where(Checkout.id == checkout_id))
    if checkout is None:
        raise HTTPException(404, detail={"code": "CHECKOUT_NOT_FOUND"})
    return await fulfillment.checkout_view(db, checkout, quote, include_initial_route=True)


@router.get("/checkouts/{checkout_id}/availability")
async def get_checkout_availability(checkout_id: UUID, db: Database, identity: CurrentUser):
    quote = await fulfillment.owned_quote(db, checkout_id, identity.user.id)
    checkout = await db.get(Checkout, checkout_id)
    result = {"evaluators": [], "centers": []}
    if quote.timing != "now" or checkout is None or checkout.status not in {"searching", "awaiting_assignment"}:
        return result
    await limit(db, "checkout_map", str(identity.user.id), 16, 60)
    criteria = SearchInput.model_validate({key: quote.details[key] for key in (
        "market_id", "service_type_id", "vehicle_class_id", "modality", "timing", "location",
    )})
    offered = None
    if quote.channel == "automatic":
        timestamp = now()
        offers = await fulfillment.offer_rows(db, checkout_id, CheckoutOffer.notified_at.is_not(None))
        active = [offer for offer in offers if offer.status == "offered" and offer.expires_at is not None
                  and offer.expires_at > timestamp]
        offered = {offer.provider_id for offer in active}
        radius_index = max((offer.radius_index for offer in offers), default=0)
        radii = quote.details["rules"]["radii_km"]
        result["search"] = {"radius_meters": radii[radius_index] * 1000 if radius_index < len(radii) else None,
                            "expanded": radius_index > 0, "awaiting_response": bool(active)}
    if criteria.modality == "center":
        result["centers"] = (await fulfillment.available_center_locations(db, checkout_id)
                             if quote.channel == "automatic" else await nearby_centers(db, criteria))
    else:
        if offered is None or offered:
            result["evaluators"] = await nearby_presence(db, identity.user.id, criteria, offered_providers=offered)
    return result


@router.post("/checkouts/{checkout_id}/accept-evaluator", response_model=CheckoutView)
async def accept_live_evaluator(checkout_id: UUID, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    quote = await fulfillment.owned_quote(db, checkout_id, actor.id, lock=True)
    checkout, request = await fulfillment.locked_checkout(db, checkout_id)
    if checkout.status == "assigned":
        return await fulfillment.checkout_view(db, checkout, quote, include_initial_route=True)
    if checkout.status != "awaiting_customer" or request is None:
        raise HTTPException(409, detail={"code": "EVALUATOR_NOT_WAITING_FOR_CUSTOMER"})
    if quote.details.get("center_customer_confirmation") and checkout.deadline <= now():
        raise HTTPException(409, detail={"code": "CENTER_CONFIRMATION_EXPIRED"})
    checkout.status = "assigned"
    checkout.next_action_at = None
    assigned = (await db.execute(select(Booking.id, CalendarBlock.evaluator_id).join(
        CalendarBlock, CalendarBlock.id == Booking.calendar_block_id,
    ).where(Booking.request_id == request.id))).one_or_none()
    if assigned:
        await customer_booking_push(db, actor.id, assigned.id, checkout.id)
        await enqueue_push(db, {assigned.evaluator_id}, "assigned", assigned.id)
    await db.execute(text("SELECT pg_notify('evaluator_realtime', 'refresh')"))
    await db.flush()
    return await fulfillment.checkout_view(db, checkout, quote, include_initial_route=True)


@router.get("/me/payment-methods")
async def payment_methods(db: Database, identity: CurrentUser):
    await require_customer(db, identity.user.id)
    return [*await dlocal_cards.methods(db, identity.user.id), *await list_methods(db, identity.user.id)]


@router.get("/me/pending-checkouts", response_model=list[PendingCheckoutView])
async def pending_checkouts(db: Database, identity: CurrentUser):
    query = (
        select(Checkout.id, Checkout.status, CheckoutQuote.starts_at,
               CheckoutQuote.details["vehicle_description"].as_string().label("vehicle_description"), VehicleModel.photo_key)
        .join(CheckoutQuote, CheckoutQuote.id == Checkout.id)
        .outerjoin(VehicleModel, checkout_vehicle())
        .where(CheckoutQuote.customer_id == identity.user.id, CheckoutQuote.timing == "now",
               Checkout.status.in_(("searching", "awaiting_assignment")))
        .order_by(Checkout.created_at.desc(), Checkout.id)
        .limit(20)
    )
    return [PendingCheckoutView(id=checkout_id, status=status, starts_at=starts_at,
                                vehicle_description=description, vehicle_photo_url=photo_url(key))
            for checkout_id, status, starts_at, description, key in await db.execute(query)]


@router.get("/me/scheduled-checkouts", response_model=list[ScheduledCheckoutView])
async def customer_scheduled_checkouts(db: Database, identity: CurrentUser, before: UUID | None = None,
                                       limit: PageLimit = 20):
    await require_customer(db, identity.user.id)
    return await appointments.customer_appointments(db, identity.user.id, before, limit)


@router.get("/me/activity-checkouts", response_model=list[ActivityCheckoutView])
async def customer_activity_checkouts(db: Database, identity: CurrentUser, before: UUID | None = None,
                                      limit: PageLimit = 20, updated_at_desc: bool = False):
    await require_customer(db, identity.user.id)
    return await appointments.customer_appointments(db, identity.user.id, before, limit, timing=None, updated_at_desc=updated_at_desc)


@router.get("/me/activity-checkouts/{checkout_id}", response_model=ActivityCheckoutDetailView)
async def customer_activity_checkout(checkout_id: UUID, db: Database, identity: CurrentUser):
    await require_customer(db, identity.user.id)
    return await appointments.customer_appointment_detail(db, identity.user.id, checkout_id)


@router.get("/evaluator/scheduled-checkout-offers", response_model=list[ScheduledCheckoutOfferView])
async def evaluator_scheduled_checkouts(db: Database, identity: CurrentUser, assigned: bool = False,
                                        after: UUID | None = None, limit: PageLimit = 20):
    if not assigned:
        await ensure_module(db, "evaluator_agenda")
    return await appointments.evaluator_appointments(db, identity.user.id, assigned, after, limit)


@router.get("/me/active-flow")
async def active_customer_flow(db: Database, identity: CurrentUser):
    flow = await fulfillment.active_customer_flow(db, identity.user.id)
    return {"checkout_id": flow["checkout_id"], "booking_id": flow["booking_id"]} if flow else None


@router.post("/checkouts/{checkout_id}/cancel", response_model=CheckoutView)
async def cancel_checkout(
    checkout_id: UUID, db: Database, identity: CurrentUser, data: CheckoutCancellation | None = None,
):
    actor = await confirm_current_session(db, identity)
    return await fulfillment.cancel_owned(db, checkout_id, actor.id, data.reason if data else None,
                                          pending_only=data.pending_only if data else False,
                                          accepted_fee_minor=data.accepted_fee_minor if data else None)


@router.get("/checkouts/{checkout_id}/cancellation-preview", response_model=CancellationPreview)
async def preview_checkout_cancellation(checkout_id: UUID, db: Database, identity: CurrentUser):
    quote = await fulfillment.owned_quote(db, checkout_id, identity.user.id)
    checkout = await db.get(Checkout, checkout_id)
    if checkout is None:
        raise HTTPException(404, detail={"code": "CHECKOUT_NOT_FOUND"})
    return await cancellation.preview(db, quote, checkout, await db.get(Payment, checkout_id))


@router.post("/admin/checkouts/{checkout_id}/cancellation-waiver", status_code=204)
async def waive_checkout_cancellation(checkout_id: UUID, data: CancelRequest, db: Database, identity: PlatformAdmin):
    actor = await confirm_current_session(db, identity)
    reason = (data.reason or "").strip()
    if not reason:
        raise HTTPException(422, detail={"code": "CANCELLATION_REASON_REQUIRED"})
    quote = await db.get(CheckoutQuote, checkout_id, with_for_update=True)
    checkout = await db.get(Checkout, checkout_id, with_for_update=True)
    if quote is None or checkout is None:
        raise HTTPException(404, detail={"code": "CHECKOUT_NOT_FOUND"})
    payment = await db.get(Payment, checkout_id, with_for_update=True)
    if quote.details.get("cancellation_waiver"):
        return
    if checkout.status == "cancelled" and payment and payment.status == "captured":
        charge = (payment.cancellation_details or {}).get("fee_minor", 0)
        if not charge or payment.mode != "simulated":
            raise HTTPException(409, detail={"code": "CANCELLATION_REFUND_REVIEW_REQUIRED"})
        await payments.refund(db, checkout_id)
    if checkout.status == "cancelled" and payment and payment.status == "authorized":
        # A provider may have completed an operation whose response was lost. Reconcile it before changing the amount.
        raise HTTPException(409, detail={"code": "CANCELLATION_REFUND_REVIEW_REQUIRED"})
    quote.details = {**quote.details, "cancellation_waiver": {"reason": reason, "at": now().isoformat()}}
    audit(db, "cancellation_fee_waived", actor.id, checkout_id)


@router.post("/admin/checkouts/{checkout_id}/cancellation-fee-kept", status_code=204)
async def keep_checkout_cancellation_fee(checkout_id: UUID, db: Database, identity: PlatformAdmin):
    actor = await confirm_current_session(db, identity)
    quote = await db.get(CheckoutQuote, checkout_id)
    checkout = await db.get(Checkout, checkout_id)
    if quote is None or checkout is None or checkout.request_id is None:
        raise HTTPException(404, detail={"code": "CHECKOUT_NOT_FOUND"})
    request = await db.get(InspectionRequest, checkout.request_id, with_for_update=True)
    payment = await db.get(Payment, checkout_id)
    if (request.cancelled_by_kind != "customer" or quote.details.get("cancellation_waiver")
            or not payment or payment.status != "captured"):
        raise HTTPException(409, detail={"code": "CANCELLATION_ALREADY_DECIDED"})
    if request.cancellation_review is None:
        request.cancellation_review = {"kept": True, "at": now().isoformat(), "actor_id": str(actor.id)}
        audit(db, "cancellation_fee_kept", actor.id, checkout_id)


@router.get("/admin/evaluators/{evaluator_id}/cancellation-history")
async def evaluator_cancellation_history(evaluator_id: UUID, db: Database, identity: PlatformAdmin):
    return await cancellation_review.evaluator_history(db, evaluator_id)


@router.put("/admin/inspection-requests/{request_id}/cancellation-review", status_code=204)
async def review_provider_cancellation(
    request_id: UUID, data: cancellation_review.ReviewDecision, db: Database, identity: PlatformAdmin,
):
    actor = await confirm_current_session(db, identity)
    await cancellation_review.record_review(db, request_id, actor.id, data)


@router.get("/me/checkout-offers")
async def checkout_offers(db: Database, identity: CurrentUser, limit: PageLimit = 30, company_id: UUID | None = None):
    return await fulfillment.inbox(db, identity.user.id, limit, company_id)


@router.get("/checkout-offers/{offer_id}/eligible-evaluators")
async def offer_evaluators(offer_id: UUID, db: Database, identity: CurrentUser):
    return await fulfillment.offer_technicians(db, identity.user.id, offer_id)


@router.post("/checkout-offers/{offer_id}/accept")
async def accept_offer(offer_id: UUID, db: Database, identity: CurrentUser, data: Acceptance | None = None):
    actor = await confirm_current_session(db, identity)
    return await fulfillment.respond(db, actor.id, offer_id, True, data.evaluator_id if data else None)


@router.post("/checkout-offers/{offer_id}/decline")
async def decline_offer(offer_id: UUID, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    return await fulfillment.respond(db, actor.id, offer_id, False)


@router.post("/checkout-offers/{offer_id}/withdraw")
async def withdraw_offer(offer_id: UUID, db: Database, identity: CurrentUser, data: CancelRequest | None = None):
    actor = await confirm_current_session(db, identity)
    return await fulfillment.relinquish(db, actor.id, offer_id, data.reason if data else None)


@router.post(
    "/independent-requests/{request_id}/proposals/{proposal_id}/checkout-quote",
    status_code=201, response_model=CheckoutQuoteView,
)
async def checkout_from_proposal(
    request_id: UUID, proposal_id: UUID, db: Database, identity: CurrentUser, data: ProposalCheckoutInput | None = None,
):
    quote, version = await preview_proposal(db, identity.user.id, request_id, proposal_id, data.extras if data else set())
    return await checkout_quote_response(db, quote, version)
