from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import Integer, cast, literal, or_, select, text, true, update
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.payments.services import dlocal_go_sandbox as dlocal
from app.modules.checkout.services import scheduled_payment
from app.modules.payments.services import paypal_sandbox as paypal, routing
from app.modules.bookings.journey_status import journey_status
from app.modules.bookings.schedule_rules import validate_scheduled_start
from app.modules.auth.repositories.authentication import audit
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.journey import BookingJourney
from app.modules.inspections.models.inspection import Inspection
from app.modules.bookings.services.booking import (
    confirm_booking, current_provider, eligible_evaluators, validate_location,
)
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.catalog.models.service_type import ServiceType
from app.modules.centers.models.center import Center
from app.modules.checkout.models.checkout import Checkout, CheckoutOffer, CheckoutPolicy, CheckoutQuote, DispatchProfile
from app.modules.checkout.repositories.activity_vehicles import checkout_vehicle
from app.modules.checkout.repositories.customer_confirmation import accepted_offer
from app.modules.checkout.schemas.checkout import CheckoutQuoteView, CustomerPrice, PriceView, Rules, SearchInput
from app.modules.checkout.services import cancellation, search
from app.modules.companies.models.company import Company
from app.modules.dispatch.services.invitation import close_dispatch, require_collecting
from app.modules.proposals.services.proposal import proposal_record, require_active
from app.modules.requests.services.independent import owned_independent
from app.modules.eligibility.models.coverage import HomeCoverage
from app.modules.markets.models.market import Market
from app.modules.memberships.models.membership import CompanyMembership
from app.modules.memberships.permissions import holds
from app.modules.notifications.services.push import checkout_offer_push, enqueue_push, journey_push
from app.modules.payments.models.payment import Payment
from app.modules.payments.services import payment as payments
from app.modules.platform.settings import ensure_module
from app.modules.pricing.models.rate import ProviderRate, Quote, RateVersion
from app.modules.pricing.schemas.rate import ServiceSlot
from app.modules.providers.models.provider import Provider
from app.modules.providers.repositories.provider import published_providers
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.repositories.inspection_request import RequestRecord
from app.modules.requests.services.inspection_request import cancel_inspection
from app.modules.rewards.services.coupons import require_coupon
from app.modules.rewards.services.pricing import final_price, without_coupon
from app.modules.users.models.user import User
from app.modules.vehicles.models.vehicle import VehicleModel
from app.modules.vehicles.repositories.catalog import published_models
from app.modules.vehicles.services.catalog_photos import photo_url
from app.roles.evaluator.models import SearchPresence
from app.roles.evaluator.presence import active_searches, in_search_radius

LIVE_DISPATCH_RECHECK = timedelta(seconds=5)
SCHEDULED_CANDIDATE_RECHECK = timedelta(minutes=2)


def unavailable() -> HTTPException:
    return HTTPException(409, detail={"code": "CHECKOUT_OFFER_UNAVAILABLE"})


def quote_view(quote: CheckoutQuote, version: int) -> CheckoutQuoteView:
    rules = quote.details["rules"]
    open_search = quote.channel == "automatic" and not quote.details.get("center_id")
    terms = cancellation.terms_for_quote(quote)
    return CheckoutQuoteView(
        id=quote.id, channel=quote.channel, timing=quote.timing, starts_at=quote.starts_at.astimezone(UTC),
        expires_at=quote.expires_at.astimezone(UTC), policy_version=version, price=quote.price,
        price_is_maximum=quote.details.get("price_is_maximum", False),
        map_areas=quote.details.get("map_areas", []), duration_minutes=quote.details["duration_minutes"],
        cancellation_window_minutes=rules["cancellation_window_minutes"],
        cancellation_fee_bps=0 if rules.get("cancellation") else rules["cancellation_fee_bps"],
        cancellation_policy_id=quote.policy_id if terms else None, cancellation_terms=terms,
        location_options=[] if open_search else quote.details["location_options"],
    )


async def owned_quote(db: AsyncSession, checkout_id: UUID, customer_id: UUID, *, lock: bool = False) -> CheckoutQuote:
    query = select(CheckoutQuote).where(CheckoutQuote.id == checkout_id, CheckoutQuote.customer_id == customer_id)
    if lock:
        query = query.with_for_update()
    quote = await db.scalar(query)
    if quote is None:
        raise HTTPException(404, detail={"code": "CHECKOUT_NOT_FOUND"})
    return quote


async def checkout_view(db: AsyncSession, checkout: Checkout, quote: CheckoutQuote | None = None, *,
                        include_initial_route: bool = False) -> dict:
    if quote is None:
        quote = await db.get(CheckoutQuote, checkout.id)
    policy = await db.get(CheckoutPolicy, quote.policy_id)
    payment = await db.get(Payment, checkout.id)
    booking = await db.scalar(select(Booking).where(Booking.request_id == checkout.request_id)) if checkout.request_id else None
    pending_evaluator = None
    route = None
    view = quote_view(quote, policy.version).model_dump()
    modality = quote.details["modality"]
    if booking and (modality == "center" or checkout.status == "awaiting_customer"
                    or (include_initial_route and checkout.status == "assigned")):
        offer = await db.scalar(accepted_offer(checkout.id))
        if modality == "center" and offer:
            booking_quote = await db.get(Quote, offer.booking_quote_id)
            view["location_options"] = [option for option in quote.details["location_options"]
                                        if str(option["center_id"]) == str(booking_quote.center_id)]
            if not view["location_options"] and (location := offer.details.get("location_option")):
                view["location_options"] = [location]
            view["price"] = CustomerPrice.model_validate(final_price(quote, offer)).model_dump()
            view["price_is_maximum"] = False
            view["duration_minutes"] = (booking_quote.ends_at - booking_quote.starts_at) // timedelta(minutes=1)
        if checkout.status == "awaiting_customer" and offer:
            block = await db.get(CalendarBlock, booking.calendar_block_id)
            pending_evaluator = {"id": block.evaluator_id, "full_name": booking.evaluator_name}
        if offer and (checkout.status == "awaiting_customer" or (include_initial_route and checkout.status == "assigned")):
            route = offer.details.get("route")
    return {
        **view, "modality": modality,
        "location": quote.details.get("location"), "vehicle_description": quote.details.get("vehicle_description"),
        "meeting_address": checkout.meeting_address or quote.details.get("meeting_address"),
        "status": checkout.status, "request_id": checkout.request_id, "booking_id": booking.id if booking else None,
        "assignment_deadline": checkout.deadline.astimezone(UTC), "payment": payments.payment_view(payment) if payment else None,
        "pending_evaluator": pending_evaluator, "route": route,
        "replacing": checkout.status == "searching" and bool(await db.scalar(select(replacement_exists(checkout.id)))),
        "schedule_retry": (await schedule_retry(db, quote)
                           if checkout.status == "unfulfilled" and quote.timing == "now" else None),
    }


async def offer_rows(db: AsyncSession, checkout_id: UUID, *filters) -> list[CheckoutOffer]:
    return list((await db.scalars(select(CheckoutOffer).where(
        CheckoutOffer.checkout_id == checkout_id, *filters,
    ).order_by(CheckoutOffer.rank))).all())


async def schedule_retry(db: AsyncSession, quote: CheckoutQuote) -> dict | None:
    details = quote.details
    if not details.get("vehicle_model_id") or not details.get("vehicle_year"):
        return None
    selected = (await db.execute(published_models().where(
        VehicleModel.id == UUID(details["vehicle_model_id"]),
    ))).one_or_none()
    market = await db.get(Market, UUID(details["market_id"]))
    service = await db.get(ServiceType, UUID(details["service_type_id"]))
    if selected is None or market is None or not market.active or service is None or not service.active:
        return None
    vehicle, category = selected
    return {
        "vehicle": {"id": vehicle.id, "make": vehicle.make, "model": vehicle.model, "category": category.name,
                    "category_code": category.code, "vehicle_class_id": category.id,
                    "photo_url": photo_url(vehicle.photo_key)},
        "year": details["vehicle_year"], "vin": details.get("vin"), "vehicle_details": details.get("vehicle_details"),
        "market": {"id": market.id, "name": market.name, "timezone": market.timezone},
        "service": {"id": service.id, "name": service.name},
    }


async def immediate_providers(
    db: AsyncSession, offers: list[CheckoutOffer], timestamp: datetime,
    *, home_destination: dict | None = None,
) -> dict[UUID, bool]:
    """Companies receive offers through their inbox. Independent evaluators must be online."""
    if not offers:
        return {}
    providers = (await db.execute(published_providers().with_only_columns(Provider.id, Provider.evaluator_id).where(
        Provider.id.in_({offer.provider_id for offer in offers}),
    ))).all()
    evaluators = [evaluator_id for _, evaluator_id in providers if evaluator_id is not None]
    positions = await db.scalars(active_searches(timestamp).where(SearchPresence.user_id.in_(evaluators)))
    online = {presence.user_id for presence in positions
              if home_destination is None or in_search_radius(presence, **home_destination)}
    return {provider_id: evaluator_id is not None for provider_id, evaluator_id in providers
            if evaluator_id is None or evaluator_id in online}


async def available_center_locations(db: AsyncSession, checkout_id: UUID) -> list[dict]:
    offers = await offer_rows(db, checkout_id, CheckoutOffer.status.in_(("queued", "offered")))
    ready = await immediate_providers(db, offers, now())
    eligible = [offer.id for offer in offers if offer.provider_id in ready]
    if not eligible:
        return []
    points = await db.scalars(select(Quote.center_snapshot).join(Center, Center.id == Quote.center_id)
                              .join(CheckoutOffer, CheckoutOffer.booking_quote_id == Quote.id)
                              .where(CheckoutOffer.id.in_(eligible), Center.active.is_(True))
                              .order_by(CheckoutOffer.rank))
    centers = dict.fromkeys(
        (point["latitude"], point["longitude"]) for point in points
    )
    return [{"latitude": lat, "longitude": lng} for lat, lng in list(centers)[:12]]


async def advance(db: AsyncSession, checkout: Checkout, quote: CheckoutQuote) -> None:
    timestamp = now()
    if checkout.status != "searching":
        return
    if quote.timing == "scheduled" and timestamp < quote.starts_at:
        # Honor the appointment window even for searches created with earlier round deadlines.
        checkout.deadline = quote.starts_at
        candidates = await offer_rows(db, checkout.id, CheckoutOffer.status.in_(("queued", "offered", "expired")))
        if candidates:
            for offer in candidates:
                offer.status = "offered"
                offer.notified_at = offer.notified_at or timestamp
                offer.expires_at = checkout.deadline
                await checkout_offer_push(db, offer, True)
            checkout.next_action_at = checkout.deadline
            return
    active = await offer_rows(db, checkout.id, CheckoutOffer.status == "offered")
    for offer in active:
        if offer.expires_at <= timestamp or checkout.deadline <= timestamp:
            offer.status = "expired"
    live = [offer for offer in active if offer.status == "offered"]
    center = quote.details["modality"] == "center"
    immediate = quote.timing == "now" and (not center or quote.channel == "automatic")
    if live and not immediate:
        checkout.next_action_at = min(offer.expires_at for offer in live)
        return

    queued = await offer_rows(db, checkout.id, CheckoutOffer.status == "queued")
    if checkout.deadline > timestamp and not queued and not live and quote.details.get("wait_for_candidates"):
        interval = SCHEDULED_CANDIDATE_RECHECK if quote.timing == "scheduled" else LIVE_DISPATCH_RECHECK
        checkout.next_action_at = min(checkout.deadline, timestamp + interval)
        return
    if checkout.deadline <= timestamp or (not queued and not live):
        for offer in queued:
            offer.status = "withdrawn"
        payment = await payments.require_authorization(db, checkout.id)
        await payments.release(db, payment)
        await finish_unfulfilled(db, checkout, quote)
        return

    rules = quote.details["rules"]
    candidates = queued
    if immediate:
        destination = quote.details["location"] if not center and rules.get("enforce_home_coverage") else None
        ready = await immediate_providers(db, live + queued, timestamp, home_destination=destination)
        for offer in live:
            if offer.provider_id not in ready:
                offer.status = "queued"
                offer.expires_at = None
                queued.append(offer)
        live = [offer for offer in live if offer.status == "offered"]
        use_independents = any(ready.values())
        candidates = sorted(
            (offer for offer in queued if offer.provider_id in ready
             and (center or ready[offer.provider_id] == use_independents)),
            key=lambda offer: offer.rank,
        )

    round_expires = min(checkout.deadline, timestamp + timedelta(seconds=rules["round_seconds"]))
    slots = max(0, rules["round_size"] - len(live))
    wave = ([offer for offer in candidates if offer.radius_index == candidates[0].radius_index][:slots]
            if candidates else [])
    for offer in wave:
        offer.status = "offered"
        offer.notified_at = timestamp
        offer.expires_at = round_expires
        await checkout_offer_push(db, offer, False)
    if immediate and wave:
        await db.execute(text("SELECT pg_notify('evaluator_realtime', 'refresh')"))
    deadlines = [offer.expires_at for offer in live + wave]
    if immediate:
        deadlines.append(min(checkout.deadline, timestamp + LIVE_DISPATCH_RECHECK))
    checkout.next_action_at = min(deadlines)


async def finish_unfulfilled(db: AsyncSession, checkout: Checkout, quote: CheckoutQuote) -> None:
    checkout.status = "unfulfilled"
    checkout.next_action_at = None
    if quote.timing == "now" and quote.channel == "automatic":
        await enqueue_push(db, {quote.customer_id}, "live_unfulfilled", checkout.id)
        await journey_push(db, quote.customer_id, checkout.id, f"unfulfilled:{int(now().timestamp())}")
    await db.execute(text("SELECT pg_notify('evaluator_realtime', 'refresh')"))


async def materialize(
    db: AsyncSession, checkout: Checkout, offer: CheckoutOffer, actor_id: UUID, evaluator_id: UUID | None,
) -> None:
    checkout_quote = await db.get(CheckoutQuote, checkout.id)
    provider = await db.scalar(published_providers().where(Provider.id == offer.provider_id))
    if provider is None:
        raise unavailable()
    capabilities = await db.get(DispatchProfile, provider.id)
    required = checkout_quote.details["rules"]["required_capabilities"]
    if required and (capabilities is None or not set(required).issubset(capabilities.signals["capabilities"])):
        raise unavailable()
    quote = await db.get(Quote, offer.booking_quote_id)
    rate = await db.get(ProviderRate, quote.rate_id)
    current_rate = await db.get(RateVersion, (rate.id, rate.current_version))
    if not current_rate.active:
        raise unavailable()
    enforce_coverage = checkout_quote.details["rules"].get("enforce_home_coverage", False)
    flexible = provider.evaluator_id is not None and provider.accept_any_request
    if quote.center_id is None and (enforce_coverage or not flexible):
        coverage = await db.get(HomeCoverage, provider.id)
        if (not coverage or [coverage.latitude, coverage.longitude] != offer.details["origin"]
                or (enforce_coverage and quote.distance_meters > coverage.max_drive_meters)):
            raise HTTPException(409, detail={"code": "HOME_COVERAGE_CHANGED"})
    proposal = None
    if "proposal_id" in checkout_quote.details:
        request_id = UUID(checkout_quote.details["proposal_request_id"])
        proposal_id = UUID(checkout_quote.details["proposal_id"])
        request, details, _ = await owned_independent(db, checkout_quote.customer_id, request_id, lock=True)
        require_collecting(request, details)
        proposal, _, _ = await proposal_record(db, request_id, proposal_id)
        require_active(proposal)
    else:
        request = InspectionRequest(
            quote_id=quote.id if provider.company_id else None, company_id=provider.company_id,
            provider_name=provider.display_name if provider.company_id else None, created_at=now(),
            status="awaiting_assignment" if provider.company_id else "collecting",
            scheduled_publication=checkout_quote.timing == "scheduled",
        )
        db.add(request)
        await db.flush()
    checkout.request_id = request.id
    await db.flush()

    record = RequestRecord(request, quote, rate, None, None)
    if provider.company_id and evaluator_id is None:
        _, market = await current_provider(db, record)
        await validate_location(db, record, provider, market)
        if not await eligible_evaluators(db, record, provider, market):
            raise HTTPException(409, detail={"code": "EVALUATOR_UNAVAILABLE"})
        checkout.status = "awaiting_assignment"
        checkout.next_action_at = checkout.deadline
        await checkout_offer_push(db, offer, checkout_quote.timing == "scheduled", assign=True)
    else:
        assigned_id = evaluator_id if provider.company_id else provider.evaluator_id
        await confirm_booking(
            db, record, assigned_id, actor_id,
            allow_outside_schedule=("outside_schedule" in offer.details.get("criteria_warnings", [])
                                    or "schedule_not_configured" in offer.details.get("criteria_warnings", [])),
        )
    if proposal is not None:
        proposal.status = "accepted"
        await db.flush()
        await close_dispatch(db, request.id, status="closed")
    offer.status = "accepted"
    offer.notified_at = offer.notified_at or now()
    audit(db, "checkout_provider_selected", actor_id, offer.id)


def replacement_exists(checkout_id: UUID | ColumnElement):
    # The live journey joined by active_customer_flow is for the current booking.
    return select(BookingJourney.booking_id).where(
        BookingJourney.replacement_checkout_id == checkout_id,
    ).correlate(Checkout).exists()


async def active_customer_flow(db: AsyncSession, customer_id: UUID) -> dict | None:
    row = (await db.execute(select(
        Checkout.id.label("checkout_id"), Checkout.request_id, Checkout.status, Booking.id.label("booking_id"),
        CheckoutQuote.details["vehicle_description"].as_string().label("vehicle_description"),
        VehicleModel.photo_key, Inspection.status.label("inspection_status"),
        BookingJourney.departed_at.is_not(None).label("departed"), BookingJourney.arrived_at.is_not(None).label("arrived"),
        ((Checkout.status == "searching") & replacement_exists(Checkout.id)).label("replacing"),
    ).join(CheckoutQuote, CheckoutQuote.id == Checkout.id).outerjoin(VehicleModel, checkout_vehicle()).outerjoin(
        InspectionRequest, InspectionRequest.id == Checkout.request_id,
    ).outerjoin(Booking, Booking.request_id == InspectionRequest.id).outerjoin(
        BookingJourney, BookingJourney.booking_id == Booking.id,
    ).outerjoin(
        Inspection, Inspection.booking_id == Booking.id,
    ).where(
        CheckoutQuote.customer_id == customer_id,
        or_(CheckoutQuote.timing == "now", (Checkout.status == "assigned") & (CheckoutQuote.starts_at <= now())),
        Checkout.status.in_(("searching", "awaiting_assignment", "awaiting_customer")) |
        ((Checkout.status == "assigned") & (InspectionRequest.status == "confirmed") &
         ((Inspection.id.is_(None)) | (Inspection.status != "submitted"))),
    ).order_by(Checkout.created_at.desc(), Checkout.id).limit(1))).mappings().first()
    if row is None:
        return None
    result = dict(row)
    result["vehicle_photo_url"] = photo_url(result.pop("photo_key"))
    stage = journey_status(inspection_status=result.pop("inspection_status"), departed=result.pop("departed"),
                           arrived=result.pop("arrived"))
    if result["status"] != "assigned":
        result["booking_id"] = None
    elif result["booking_id"] is not None:
        result["journey_status"] = stage
    return result


def checkout_overlap(quote: CheckoutQuote):
    duration = timedelta(minutes=quote.details["duration_minutes"])
    other_duration = cast(CheckoutQuote.details["duration_minutes"].as_string(), Integer) * literal(timedelta(minutes=1))
    return (CheckoutQuote.starts_at < quote.starts_at + duration) & (
        CheckoutQuote.starts_at + other_duration > quote.starts_at
    )


async def customer_has_conflicting_checkout(db: AsyncSession, quote: CheckoutQuote) -> bool:
    conflict = checkout_overlap(quote)
    if quote.timing == "now":
        conflict = or_(conflict, CheckoutQuote.timing == "now",
                       (Checkout.status == "assigned") & (CheckoutQuote.starts_at <= now()))
    return bool(await db.scalar(select(Checkout.id).join(
        CheckoutQuote, CheckoutQuote.id == Checkout.id,
    ).outerjoin(Booking, Booking.request_id == Checkout.request_id).outerjoin(
        Inspection, Inspection.booking_id == Booking.id,
    ).where(
        CheckoutQuote.customer_id == quote.customer_id, Checkout.id != quote.id, conflict,
        Checkout.status.in_(("searching", "awaiting_payment", "awaiting_assignment", "awaiting_customer")) |
        ((Checkout.status == "assigned") & ((Inspection.id.is_(None)) | (Inspection.status != "submitted"))),
    ).limit(1)))


async def confirm(
    db: AsyncSession, checkout_id: UUID, customer_id: UUID, method: str, *, meeting_address: str | None = None,
) -> tuple[dict, bool]:
    quote = await owned_quote(db, checkout_id, customer_id, lock=True)
    await db.get(User, customer_id, with_for_update=True)
    existing = await db.get(Checkout, checkout_id, with_for_update=True)
    if existing is not None and (existing.status != scheduled_payment.STATUS or method == scheduled_payment.METHOD):
        return await checkout_view(db, existing, quote), False
    cancellation.require_acceptance(quote)
    if method == scheduled_payment.METHOD:
        policy = await routing.read_routing(db)
        if not scheduled_payment.enabled(quote) or not routing.hosted_methods(quote, policy):
            raise HTTPException(409, detail={"code": "SCHEDULE_PAYMENT_UNAVAILABLE"})
        if scheduled_payment.deadline(quote) <= now():
            raise HTTPException(409, detail={"code": "SCHEDULE_PAYMENT_WINDOW_CLOSED"})
    else:
        await dlocal.require_idle(db, quote, resume=method == dlocal.METHOD)
        if existing is not None:
            scheduled_payment.require_window(quote)
            if method not in {paypal.METHOD, dlocal.METHOD}:
                raise HTTPException(409, detail={"code": "SCHEDULE_PAYMENT_UNAVAILABLE"})
    if quote.timing == "scheduled" and "proposal_id" not in quote.details:
        validate_scheduled_start(quote.starts_at, now())
    if await customer_has_conflicting_checkout(db, quote):
        raise HTTPException(409, detail={"code": "CUSTOMER_HAS_ACTIVE_BOOKING"})
    overlaps = (Quote.starts_at < quote.starts_at + timedelta(minutes=quote.details["duration_minutes"])) & (
        Quote.ends_at > quote.starts_at
    )
    conflict = overlaps if quote.timing == "scheduled" else or_(
        overlaps, InspectionRequest.scheduled_publication.is_(False), Quote.starts_at <= now(),
    )
    active_booking = await db.scalar(select(Booking.id).join(
        InspectionRequest, InspectionRequest.id == Booking.request_id,
    ).join(Quote, Quote.id == InspectionRequest.quote_id).outerjoin(
        Inspection, Inspection.booking_id == Booking.id,
    ).where(Quote.customer_id == customer_id, InspectionRequest.status == "confirmed",
            conflict,
            (Inspection.id.is_(None)) | (Inspection.status != "submitted")).limit(1))
    if active_booking:
        raise HTTPException(409, detail={"code": "CUSTOMER_HAS_ACTIVE_BOOKING"})
    timestamp = now()
    if quote.expires_at <= timestamp:
        raise HTTPException(409, detail={"code": "CHECKOUT_QUOTE_EXPIRED"})
    await require_coupon(db, quote)
    automatic = quote.channel == "automatic"
    direct_offer = None
    if not automatic:
        [direct_offer] = await offer_rows(db, checkout_id)
        if quote.timing == "scheduled" and "proposal_id" not in quote.details:
            criteria = SearchInput(
                **{key: quote.details[key] for key in ("market_id", "service_type_id", "vehicle_class_id", "modality", "location")},
                timing="scheduled", starts_at=quote.starts_at,
            )
            rules = Rules.model_validate(quote.details["rules"])
            booking_quote = await db.get_one(Quote, direct_offer.booking_quote_id)
            matches = await search.load_candidates(
                db, criteria, search.service_slot(criteria, rules), rules, automatic=False,
                provider_id=direct_offer.provider_id, center_id=booking_quote.center_id,
            )
            if not matches or matches[0].basis.ends_at != booking_quote.ends_at:
                raise unavailable()
        if "proposal_id" not in quote.details and (quote.timing == "scheduled" or quote.details["modality"] == "center"):
            provider = await db.get(Provider, direct_offer.provider_id)
            automatic = provider.evaluator_id is not None
    deadline = quote.starts_at
    if automatic and quote.timing == "now":
        deadline = min(deadline, timestamp + timedelta(minutes=quote.details["rules"]["search_minutes"]))
    checkout = existing or Checkout(id=checkout_id, created_at=timestamp)
    checkout.status = "searching" if automatic else "awaiting_assignment"
    checkout.deadline = deadline
    checkout.next_action_at = None
    if existing is None:
        checkout.meeting_address = (meeting_address or quote.details.get("meeting_address")) if quote.details["modality"] == "home" else None
    if "meeting_address" in quote.details:
        quote.details = {key: value for key, value in quote.details.items() if key != "meeting_address"}
    db.add(checkout)
    if method == scheduled_payment.METHOD:
        checkout.status = scheduled_payment.STATUS
        checkout.deadline = scheduled_payment.deadline(quote)
        checkout.next_action_at = max(timestamp, scheduled_payment.opens_at(quote))
        quote.expires_at = checkout.deadline
        audit(db, "checkout_scheduled_payment_pending", customer_id, checkout_id)
        await db.flush()
        return await checkout_view(db, checkout, quote), True
    await db.flush()
    await payments.authorize(db, checkout, method, quote)
    if automatic:
        await advance(db, checkout, quote)
        if quote.timing == "now" and checkout.status == "searching":
            await journey_push(db, customer_id, checkout.id, "searching", expires_at=checkout.deadline)
    else:
        await materialize(db, checkout, direct_offer, customer_id, None)
    audit(db, "checkout_authorized", customer_id, checkout_id)
    await db.flush()
    return await checkout_view(db, checkout, quote), existing is None


def provider_access(actor_id: UUID):
    manager = select(CompanyMembership.user_id).join(Company, Company.id == CompanyMembership.company_id).join(
        User, User.id == CompanyMembership.user_id,
    ).where(
        CompanyMembership.company_id == Provider.company_id, CompanyMembership.user_id == actor_id,
        CompanyMembership.active.is_(True), holds("assign"),
        Company.status == "approved", User.active.is_(True), User.email_verified_at.is_not(None),
    ).correlate(Provider).exists()
    return or_(Provider.evaluator_id == actor_id, manager)


def offer_records(actor_id: UUID | None):
    """The offers of whoever asks. The administration, without an actor, reaches all of them."""
    return select(CheckoutOffer, Checkout, CheckoutQuote, Quote, Provider).join(
        Checkout, Checkout.id == CheckoutOffer.checkout_id,
    ).join(CheckoutQuote, CheckoutQuote.id == Checkout.id).join(
        Quote, Quote.id == CheckoutOffer.booking_quote_id,
    ).join(Provider, Provider.id == CheckoutOffer.provider_id).where(
        provider_access(actor_id) if actor_id else true(), or_(CheckoutQuote.channel == "automatic",
                                      Provider.evaluator_id.is_not(None) & CheckoutQuote.details["proposal_id"].as_string().is_(None)
                                      & or_(CheckoutQuote.timing == "scheduled",
                                            CheckoutQuote.details["modality"].as_string() == "center")),
    )


def offer_view(offer: CheckoutOffer, quote: CheckoutQuote, booking_quote: Quote, provider: Provider,
               service_name: str | None) -> dict:
    approximate_area = None
    if booking_quote.center_id is None:
        approximate_area = {key: round(value, 2) for key, value in quote.details["location"].items()}
    return {
        "id": offer.id, "provider_id": provider.id, "company_id": provider.company_id, "timing": quote.timing,
        "service_type_id": quote.details["service_type_id"], "vehicle_class_id": quote.details["vehicle_class_id"],
        "service_name": service_name, "vehicle_description": quote.details.get("vehicle_description"),
        "modality": quote.details["modality"], "market_id": quote.details["market_id"],
        "center": booking_quote.center_snapshot, "approximate_area": approximate_area, "distance_meters": offer.details["distance_meters"],
        "starts_at": booking_quote.starts_at, "ends_at": booking_quote.ends_at,
        "duration_minutes": (booking_quote.ends_at - booking_quote.starts_at).total_seconds() // 60,
        "expires_at": offer.expires_at, "notified_at": offer.notified_at,
        "seconds_left": max(0, int((offer.expires_at - now()).total_seconds())),
        "currency": quote.price["currency"],
        "provider_net_minor": offer.details.get("price", quote.price)["provider_net_minor"],
    }


async def inbox(db: AsyncSession, actor_id: UUID, limit: int, company_id: UUID | None = None) -> list[dict]:
    query = offer_records(actor_id).where(
        Checkout.status == "searching", CheckoutOffer.status == "offered", CheckoutOffer.expires_at > now(),
        Provider.id.in_(published_providers().with_only_columns(Provider.id)),
    )
    if company_id is not None:
        query = query.where(Provider.company_id == company_id)
    query = query.join(ProviderRate, ProviderRate.id == Quote.rate_id).join(
        ServiceType, ServiceType.id == ProviderRate.service_type_id,
    ).add_columns(ServiceType.name)
    rows = await db.execute(query.order_by(CheckoutOffer.expires_at, CheckoutOffer.id).limit(limit))
    return [offer_view(offer, quote, booking_quote, provider, service)
            for offer, _, quote, booking_quote, provider, service in rows]


async def respond(
    db: AsyncSession, actor_id: UUID, offer_id: UUID, accept: bool, evaluator_id: UUID | None = None,
    route: dict | None = None,
) -> dict:
    query = offer_records(actor_id).where(CheckoutOffer.id == offer_id, CheckoutOffer.notified_at.is_not(None))
    customer_id = await db.scalar(query.with_only_columns(CheckoutQuote.customer_id))
    if customer_id is None:
        raise HTTPException(404, detail={"code": "CHECKOUT_OFFER_NOT_FOUND"})
    # Users go before checkouts: a cancellation already holds the customer when it asks for the checkout.
    await db.get(User, customer_id, with_for_update=True)
    key = await db.scalar(query.with_only_columns(Checkout.id).with_for_update(of=Checkout))
    if key is None:
        raise HTTPException(404, detail={"code": "CHECKOUT_OFFER_NOT_FOUND"})
    row = (await db.execute(query)).one_or_none()
    if row is None:
        raise HTTPException(404, detail={"code": "CHECKOUT_OFFER_NOT_FOUND"})
    offer, checkout, quote, _, provider = row
    if accept and offer.status == "accepted" and checkout.status in {"assigned", "awaiting_customer"}:
        booking = await db.scalar(select(Booking).where(Booking.request_id == checkout.request_id))
        block = await db.get(CalendarBlock, booking.calendar_block_id)
        if evaluator_id is not None and block.evaluator_id != evaluator_id:
            raise unavailable()
        return {"status": checkout.status, "booking_id": booking.id}
    if not accept and offer.status == "declined":
        return {"status": "declined"}
    if checkout.status != "searching" or offer.status != "offered" or offer.expires_at <= now():
        raise unavailable()
    if not accept:
        offer.status = "declined"
        await db.flush()
        await advance(db, checkout, quote)
        return {"status": "declined"}
    if provider.company_id is None:
        await ensure_module(db, "evaluator_agenda" if quote.timing == "scheduled" else "evaluator_search")
        if quote.timing == "now" and quote.details["modality"] == "home" and quote.details["rules"].get("enforce_home_coverage"):
            destination = quote.details["location"]
            if provider.id not in await immediate_providers(db, [offer], now(), home_destination=destination):
                raise unavailable()
    if (provider.company_id is not None) != (evaluator_id is not None):
        raise HTTPException(422, detail={"code": "COMPANY_TECHNICIAN_REQUIRED" if provider.company_id
                                         else "INDEPENDENT_TECHNICIAN_FIXED"})

    if await customer_has_conflicting_checkout(db, quote):
        raise HTTPException(409, detail={"code": "CUSTOMER_HAS_ACTIVE_BOOKING"})
    await payments.require_authorization(db, checkout.id)
    await materialize(db, checkout, offer, actor_id, evaluator_id)
    if offer.expires_at <= now() or checkout.deadline <= now():
        raise unavailable()
    for other in await offer_rows(db, checkout.id, CheckoutOffer.status == "offered", CheckoutOffer.id != offer.id):
        # A candidate already invited in the winning wave may participate again if the winner backs out.
        other.status = "queued"
    if route is not None:
        offer.details = {**offer.details, "route": route}
    await db.flush()
    booking_id = await db.scalar(select(Booking.id).where(Booking.request_id == checkout.request_id))
    return {"status": checkout.status, "booking_id": booking_id}


async def locked_checkout(db: AsyncSession, checkout_id: UUID) -> tuple[Checkout, InspectionRequest | None]:
    current = await db.get(Checkout, checkout_id)
    if current is None:
        raise HTTPException(404, detail={"code": "CHECKOUT_NOT_FOUND"})
    request_id = current.request_id
    request = await db.get(InspectionRequest, request_id, with_for_update=True) if request_id else None
    checkout = await db.get(Checkout, checkout_id, with_for_update=True, populate_existing=True)
    if checkout.request_id != request_id:
        raise HTTPException(409, detail={"code": "CHECKOUT_CHANGED_RETRY"})
    return checkout, request


async def cancel_owned(
    db: AsyncSession, checkout_id: UUID, actor_id: UUID, reason: str | None = None, *, pending_only: bool = False,
    accepted_fee_minor: int | None = None,
) -> dict:
    quote = await owned_quote(db, checkout_id, actor_id)
    checkout, request = await locked_checkout(db, checkout_id)
    if pending_only and checkout.status == "assigned":
        return await checkout_view(db, checkout, quote, include_initial_route=True)
    if checkout.status in {"cancelled", "unfulfilled"}:
        return await checkout_view(db, checkout, quote)
    if checkout.status == scheduled_payment.STATUS:
        checkout.status = "cancelled"
        checkout.next_action_at = None
        audit(db, "checkout_pending_payment_cancelled", actor_id, checkout_id)
        await db.flush()
        return await checkout_view(db, checkout, quote)
    if request:
        booking = await db.scalar(select(Booking).where(Booking.request_id == request.id))
        block = await db.get(CalendarBlock, booking.calendar_block_id) if booking else None
        realtime_wait = checkout.status == "awaiting_customer"
        await cancel_inspection(db, request, quote.starts_at, actor_id, "customer", reason, block=block, force=realtime_wait)
    else:
        realtime_wait = False
    await payments.cancel_checkout(db, checkout, "customer", waive_fee=realtime_wait, accepted_fee_minor=accepted_fee_minor)
    if quote.timing == "now":
        await journey_push(db, actor_id, checkout.id, f"ended:{int(now().timestamp())}")
    if realtime_wait:
        await db.execute(text("SELECT pg_notify('evaluator_realtime', 'refresh')"))
    await db.flush()
    return await checkout_view(db, checkout, quote)


async def replace_live_assignment(db: AsyncSession, request: InspectionRequest, booking: Booking,
                                  journey: BookingJourney | None) -> bool:
    # The caller holds the request lock and has cancelled the booking in this transaction.
    checkout = await payments.request_checkout(db, request.id, lock=True)
    if checkout is None or checkout.status not in {"assigned", "awaiting_customer"}:
        return False
    quote = await db.get_one(CheckoutQuote, checkout.id)
    if quote.timing != "now" or quote.channel != "automatic":
        return False
    winner = await db.scalar(accepted_offer(checkout.id))
    if winner is None:
        return False
    payment = await payments.require_authorization(db, checkout.id)
    if not await payments.valid_for_replacement(db, payment):
        return False

    timestamp = now()
    rules = quote.details["rules"]
    starts_at = max(quote.starts_at, timestamp + timedelta(minutes=rules["now_lead_minutes"]))
    checkout.deadline = min(starts_at, timestamp + timedelta(minutes=rules["search_minutes"]))
    candidates = select(CheckoutOffer, Quote).join(Quote, Quote.id == CheckoutOffer.booking_quote_id).where(
        CheckoutOffer.checkout_id == checkout.id,
        CheckoutOffer.status.in_(("queued", "offered", "expired")),
    )
    # Only reuse providers and prices covered by the original authorization. Reset the time slot
    # on unused offers so a cancellation after the original arrival time can still be matched.
    for offer, booking_quote in await db.execute(candidates):
        duration = booking_quote.ends_at - booking_quote.starts_at
        booking_quote.starts_at = starts_at
        booking_quote.ends_at = starts_at + duration
        booking_quote.expires_at = checkout.deadline
        offer.status = "queued"
        offer.expires_at = None
    winner.status = "declined"
    quote.starts_at = starts_at
    checkout.request_id = None
    checkout.status = "searching"
    payment.provider_id = None
    if journey is None:
        journey = BookingJourney(booking_id=booking.id)
        db.add(journey)
    journey.replacement_checkout_id = checkout.id
    journey.latitude = journey.longitude = None
    journey.received_at = None
    journey.travel_start_distance_m = None
    await db.flush()
    await advance(db, checkout, quote)
    if checkout.status == "searching":
        await enqueue_push(db, {quote.customer_id}, "live_replacing", checkout.id,
                           event_id=booking.id, expires_at=checkout.deadline)
        await journey_push(db, quote.customer_id, checkout.id, f"searching:{booking.id}")
    return True


async def relinquish(db: AsyncSession, actor_id: UUID | None, offer_id: UUID, reason: str | None = None) -> dict:
    row = (await db.execute(offer_records(actor_id).where(
        CheckoutOffer.id == offer_id, CheckoutOffer.notified_at.is_not(None),
    ))).one_or_none()
    if row is None:
        raise HTTPException(404, detail={"code": "CHECKOUT_OFFER_NOT_FOUND"})
    offer, checkout, quote, _, provider = row
    checkout, request = await locked_checkout(db, checkout.id)
    await db.refresh(offer)
    if offer.status == "withdrawn" or (offer.status == "declined" and quote.timing == "now"):
        return {"status": "withdrawn"}
    if (offer.status != "accepted" or request is None or
        (checkout.status != "assigned" and not (
            checkout.status == "awaiting_customer" and quote.details.get("center_customer_confirmation")
        ))):
        raise unavailable()
    if cancellation.terms_for_quote(quote) and not (reason or "").strip():
        raise HTTPException(422, detail={"code": "CANCELLATION_REASON_REQUIRED"})
    booking = await db.scalar(select(Booking).where(Booking.request_id == request.id))
    block = await db.get(CalendarBlock, booking.calendar_block_id)
    immediate = quote.channel == "automatic" and quote.timing == "now"
    if immediate and await db.scalar(select(Inspection.id).where(Inspection.booking_id == booking.id)):
        raise HTTPException(409, detail={"code": "BOOKING_NOT_CANCELLABLE"})
    await cancel_inspection(db, request, quote.starts_at, actor_id,
                      "system" if actor_id is None else "company" if provider.company_id else "evaluator",
                      reason, block=block, force=immediate)
    if immediate and await replace_live_assignment(db, request, booking, await db.get(BookingJourney, booking.id)):
        await db.execute(text("SELECT pg_notify('evaluator_realtime', 'refresh')"))
        return {"status": "withdrawn"}
    payment = await payments.require_authorization(db, checkout.id)
    offer.status = "withdrawn"
    if not await payments.valid_for_replacement(db, payment):
        await payments.release(db, payment)
        await finish_unfulfilled(db, checkout, quote)
        return {"status": "withdrawn"}
    checkout.request_id = None
    checkout.status = "searching"
    # A fresh search window is allowed only within the original appointment and price.
    checkout.deadline = (quote.starts_at if quote.timing == "scheduled"
                         else min(quote.starts_at, now() + timedelta(minutes=quote.details["rules"]["search_minutes"])))
    payment.provider_id = None
    await db.flush()
    await advance(db, checkout, quote)
    return {"status": "withdrawn"}


@dataclass
class PreparedRound:
    checkout_id: UUID
    slot: ServiceSlot | None = None
    candidates: list[tuple[search.Match, PriceView]] | None = None


def due_checkouts():
    return select(Checkout).where(Checkout.next_action_at <= now()).order_by(Checkout.next_action_at, Checkout.id).limit(1)


async def prepare_round(db: AsyncSession) -> PreparedRound | None:
    checkout = await db.scalar(due_checkouts())
    if checkout is None:
        return None
    prepared = PreparedRound(checkout.id)
    quote = await db.get_one(CheckoutQuote, checkout.id)
    if checkout.status != "searching" or checkout.deadline <= now() or not quote.details.get("wait_for_candidates"):
        return prepared
    existing = await offer_rows(db, checkout.id)
    if any(offer.status == "queued" or (offer.status == "offered" and offer.expires_at > now()) for offer in existing):
        return prepared

    details = quote.details
    starts_at = quote.starts_at
    rules = Rules.model_validate(details["rules"])
    criteria = SearchInput(
        **{key: details[key] for key in ("market_id", "service_type_id", "vehicle_class_id", "modality", "location")},
        timing=quote.timing, starts_at=starts_at if quote.timing == "scheduled" else None,
    )
    slot = search.service_slot(criteria, rules, starts_at=starts_at)
    excluded = {offer.provider_id for offer in existing}
    extras = set(details["extras"])
    latest_end = starts_at + timedelta(minutes=details["duration_minutes"])
    authorized_total = without_coupon(quote.price)["total_minor"]
    matches = await search.load_candidates(db, criteria, slot, rules, automatic=True, excluded_provider_ids=excluded)
    await db.commit()  # Road routing does not hold a database connection or dispatch lock.
    try:
        ranked = await search.rank_matches(slot, rules, [
            match for match in matches if match.basis.ends_at <= latest_end
        ], restrict_radius=True)
    except HTTPException as error:
        if error.status_code < 500:
            raise
        return prepared
    candidates = [(match, search.price_match(rules, criteria, match, automatic=True, extras=extras)) for match in ranked]
    prepared.slot = slot
    prepared.candidates = [(match, price) for match, price in candidates if price.total_minor <= authorized_total]
    return prepared


async def run_round(db: AsyncSession, prepared: PreparedRound | None = None) -> bool:
    query = due_checkouts()
    if prepared is not None:
        query = query.where(Checkout.id == prepared.checkout_id)
    checkout = await db.scalar(query.with_for_update(skip_locked=True))
    if checkout is None:
        return False
    quote = await db.get(CheckoutQuote, checkout.id)
    if (prepared and prepared.slot and prepared.candidates and checkout.status == "searching"
            and checkout.deadline > now() and quote.details.get("wait_for_candidates")):
        offers = await offer_rows(db, checkout.id)
        if not any(offer.status == "queued" or (offer.status == "offered" and offer.expires_at > now()) for offer in offers):
            prior = {offer.provider_id for offer in offers}
            candidates = [(match, price) for match, price in prepared.candidates if match.basis.provider_id not in prior]
            if candidates:
                await search.store_offers(db, quote, prepared.slot, candidates, first_rank=len(offers), deadline=checkout.deadline)
                await db.flush()
    if checkout.status == scheduled_payment.STATUS:
        if now() >= checkout.deadline:
            await finish_unfulfilled(db, checkout, quote)
        else:
            await enqueue_push(db, {quote.customer_id}, "scheduled_payment_due", checkout.id, expires_at=checkout.deadline)
            checkout.next_action_at = checkout.deadline
            await db.execute(text("SELECT pg_notify('evaluator_realtime', 'refresh')"))
    elif checkout.status == "awaiting_customer" and quote.details.get("center_customer_confirmation"):
        # The other writers lock the request first. Skip it if a confirmation or cancellation is in progress.
        request = await db.get(InspectionRequest, checkout.request_id, with_for_update={"skip_locked": True})
        if request is None:
            return False
        booking = await db.scalar(select(Booking).where(Booking.request_id == request.id))
        block = await db.get(CalendarBlock, booking.calendar_block_id)
        await cancel_inspection(db, request, quote.starts_at, None, "system", "Venció el plazo de confirmación.",
                          block, force=True)
        await payments.cancel_checkout(db, checkout, "system", waive_fee=True)
        await finish_unfulfilled(db, checkout, quote)
    elif checkout.status == "awaiting_assignment":
        payment = await payments.require_authorization(db, checkout.id)
        await payments.release(db, payment)
        await finish_unfulfilled(db, checkout, quote)
    else:
        await advance(db, checkout, quote)
    return True


async def purge_expired_quote_addresses(db: AsyncSession) -> None:
    await db.execute(update(CheckoutQuote).where(
        CheckoutQuote.expires_at <= now(),
        CheckoutQuote.details.has_key("meeting_address"),
        ~select(Checkout.id).where(Checkout.id == CheckoutQuote.id).exists(),
    ).values(details=CheckoutQuote.details.op("-")("meeting_address")))


async def offer_technicians(db: AsyncSession, actor_id: UUID, offer_id: UUID) -> list:
    row = (await db.execute(offer_records(actor_id).where(
        CheckoutOffer.id == offer_id, CheckoutOffer.status == "offered", CheckoutOffer.expires_at > now(),
        Checkout.status == "searching", Provider.company_id.is_not(None),
    ))).one_or_none()
    if row is None:
        raise HTTPException(404, detail={"code": "CHECKOUT_OFFER_NOT_FOUND"})
    _, _, checkout_quote, quote, provider = row
    market = await db.get(Market, quote.market_id)
    rate = await db.get(ProviderRate, quote.rate_id)
    # The slot is identical to the one reserved on acceptance.
    record = RequestRecord(InspectionRequest(company_id=provider.company_id), quote, rate, None, None)
    return await eligible_evaluators(
        db, record, provider, market,
        capabilities=checkout_quote.details["rules"].get("required_technician_capabilities", []),
    )
