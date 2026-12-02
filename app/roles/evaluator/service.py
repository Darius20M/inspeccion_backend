from datetime import timedelta
from secrets import token_urlsafe
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import delete, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import digest, now
from app.core.config import get_settings
from app.integrations.maps.client import reverse_address
from app.modules.auth.models.authentication import AuthSession
from app.modules.auth.repositories.authentication import audit
from app.modules.auth.services.authentication import active_session
from app.modules.bookings.models.booking import Booking
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.catalog.models.service_type import ServiceType, VehicleClass
from app.modules.inspections.models.inspection import Inspection
from app.modules.markets.models.market import Market
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.checkout.models.checkout import Checkout, CheckoutOffer, CheckoutPolicy, CheckoutQuote
from app.modules.checkout.services import fulfillment
from app.modules.pricing.services.quote import great_circle_meters
from app.modules.providers.models.provider import Provider
from app.modules.providers.repositories.provider import published_providers
from app.modules.providers.services.provider import require_independent
from app.modules.users.models.user import User
from app.roles.evaluator.models import SearchPresence, SocketTicket
from app.roles.evaluator.presence import in_search_radius
from app.roles.evaluator.routing import shortest_driving_route
from app.roles.evaluator.schemas import Assignment, Position, RequestSelection, SearchRequest, Snapshot, StartSearch


async def notify(db: AsyncSession) -> None:
    # PostgreSQL only delivers this wake-up after the surrounding transaction commits.
    await db.execute(text("SELECT pg_notify('evaluator_realtime', 'refresh')"))


async def authorize_session(db: AsyncSession, user_id: UUID, session_id: UUID) -> None:
    user = await db.get(User, user_id, populate_existing=True)
    session = await db.get(AuthSession, session_id, populate_existing=True)
    if not active_session(session, user) or session.user_id != user_id:
        raise HTTPException(401, detail={"code": "INVALID_SESSION"})
    await require_independent(db, user_id)


def is_active(presence: SearchPresence | None, session_id: UUID) -> bool:
    return bool(presence and presence.session_id == session_id and presence.active and
                presence.last_seen_at > now() - timedelta(seconds=get_settings().realtime_lease_seconds))


async def published_search_provider(db: AsyncSession, user_id: UUID, *, lock: bool = False) -> UUID | None:
    query = published_providers().with_only_columns(Provider.id).where(Provider.evaluator_id == user_id)
    return await db.scalar(query.with_for_update(of=Provider) if lock else query)


async def require_search_provider(db: AsyncSession, user_id: UUID, *, lock: bool = False) -> None:
    if await published_search_provider(db, user_id, lock=lock) is None:
        raise HTTPException(403, detail={"code": "EVALUATOR_PROVIDER_INACTIVE"})


async def current_assignment(db: AsyncSession, presence: SearchPresence) -> Assignment | None:
    if not presence.assignment or presence.assignment["request"]["source"] == "test":
        return None
    result = Assignment.model_validate(presence.assignment)
    if result.booking_id:
        booking = await db.get(Booking, result.booking_id)
        request = await db.get(InspectionRequest, booking.request_id) if booking else None
        submitted = await db.scalar(select(Inspection.id).where(Inspection.booking_id == result.booking_id, Inspection.status == "submitted"))
        if not booking or not request or request.status != "confirmed" or submitted:
            return None
    offer = await db.get(CheckoutOffer, result.request.id) if result.request.source == "checkout" else None
    checkout = await db.get(Checkout, offer.checkout_id) if offer else None
    if checkout and checkout.status == "awaiting_customer":
        return result.model_copy(update={"status": "awaiting_customer"})
    return result.model_copy(update={"status": "assigned"})


async def evaluator_has_active_booking(db: AsyncSession, user_id: UUID) -> bool:
    active_inspection = or_(Inspection.id.is_(None), Inspection.status != "submitted")
    return bool(await db.scalar(select(Booking.id).join(
        InspectionRequest, InspectionRequest.id == Booking.request_id,
    ).join(CalendarBlock, CalendarBlock.id == Booking.calendar_block_id).outerjoin(
        Inspection, Inspection.booking_id == Booking.id,
    ).where(CalendarBlock.evaluator_id == user_id, CalendarBlock.status == "confirmed",
            or_(InspectionRequest.scheduled_publication.is_(False), CalendarBlock.starts_at <= now()),
            InspectionRequest.status == "confirmed", active_inspection).limit(1)))


async def start(db: AsyncSession, user_id: UUID, session_id: UUID, data: StartSearch) -> None:
    await authorize_session(db, user_id, session_id)
    await require_search_provider(db, user_id, lock=True)
    if await evaluator_has_active_booking(db, user_id):
        raise HTTPException(409, detail={"code": "EVALUATOR_HAS_ACTIVE_BOOKING"})
    # One row per evaluator also serializes start/stop/accept across processes and devices.
    await db.execute(insert(SearchPresence).values(
        user_id=user_id, session_id=session_id, search_id=uuid4(), active=False,
        latitude=data.latitude, longitude=data.longitude, radius_km=data.radius_km, last_seen_at=now(),
    ).on_conflict_do_nothing(index_elements=[SearchPresence.user_id]))
    presence = await db.get(SearchPresence, user_id, with_for_update=True, populate_existing=True)
    if presence and presence.assignment and await current_assignment(db, presence):
        raise HTTPException(409, detail={"code": "EVALUATOR_HAS_ACTIVE_BOOKING"})
    if not is_active(presence, session_id):
        presence.search_id = uuid4()
    presence.session_id = session_id
    presence.active = True
    presence.latitude, presence.longitude = data.latitude, data.longitude
    presence.radius_km = data.radius_km
    presence.last_seen_at = now()
    presence.assignment = None
    await notify(db)


async def touch(db: AsyncSession, user_id: UUID, session_id: UUID, search_id: UUID, position: Position | None = None) -> None:
    await authorize_session(db, user_id, session_id)
    await require_search_provider(db, user_id)
    presence = await db.get(SearchPresence, user_id, with_for_update=True, populate_existing=True)
    if not is_active(presence, session_id) or presence.search_id != search_id:
        raise HTTPException(409, detail={"code": "SEARCH_NOT_ACTIVE"})
    presence.last_seen_at = now()
    if position:
        presence.latitude, presence.longitude = position.latitude, position.longitude


async def stop(db: AsyncSession, user_id: UUID, session_id: UUID, search_id: UUID) -> None:
    await authorize_session(db, user_id, session_id)
    presence = await db.get(SearchPresence, user_id, with_for_update=True, populate_existing=True)
    if presence and presence.session_id == session_id and presence.search_id == search_id:
        presence.active = False
        await notify(db)


def short_name(name: str) -> str:
    parts = name.split()
    return (parts[0] + (f" {parts[-1][0]}." if len(parts) > 1 else "")) if parts else "Cliente"


def search_offer_records(user_id: UUID):
    return fulfillment.offer_records(user_id).add_columns(ServiceType.name, VehicleClass.name, Market.timezone).join(
        CheckoutPolicy, CheckoutPolicy.id == CheckoutQuote.policy_id,
    ).join(ServiceType, ServiceType.id == CheckoutPolicy.service_type_id).join(
        VehicleClass, VehicleClass.id == CheckoutPolicy.vehicle_class_id,
    ).join(Market, Market.id == CheckoutPolicy.market_id)


async def checkout_record(db: AsyncSession, user_id: UUID, request_id: UUID):
    return (await db.execute(search_offer_records(user_id).where(
        CheckoutOffer.id == request_id, Provider.evaluator_id == user_id,
    ))).one_or_none()


async def request_address(db: AsyncSession, user_id: UUID, session_id: UUID, request_id: UUID) -> str | None:
    async def available_quote() -> CheckoutQuote:
        await authorize_session(db, user_id, session_id)
        presence = await db.get(SearchPresence, user_id, populate_existing=True)
        provider_id = await published_search_provider(db, user_id) if is_active(presence, session_id) else None
        if provider_id is not None:
            record = (await db.execute(fulfillment.offer_records(user_id).where(
                Provider.id == provider_id, CheckoutOffer.id == request_id, Checkout.status == "searching",
                CheckoutOffer.status == "offered", CheckoutOffer.expires_at > now(),
                CheckoutOffer.notified_at.is_not(None), CheckoutQuote.timing == "now",
            ))).one_or_none()
            if record:
                _, _, quote, _, _ = record
                if quote.details["modality"] == "home":
                    return quote
        raise HTTPException(404, detail={"code": "REQUEST_UNAVAILABLE"})

    quote = await available_quote()
    if saved_address := quote.details.get("meeting_address"):
        return saved_address
    point = quote.details["location"]
    await db.commit()
    address = await reverse_address((point["latitude"], point["longitude"]))
    # A request can expire or be accepted by somebody else during the lookup.
    await available_quote()
    return address


async def checkout_view(db: AsyncSession, record, presence: SearchPresence, *, exact: bool = False) -> SearchRequest:
    offer, _, quote, booking_quote, provider, service_name, vehicle_class, timezone = record
    point = booking_quote.center_snapshot if booking_quote.center_id else quote.details["location"]
    if booking_quote.center_id:
        # Older center snapshots may omit coordinates; those offers are not map-search candidates.
        if "latitude" not in point or "longitude" not in point:
            raise HTTPException(409, detail={"code": "REQUEST_LOCATION_UNAVAILABLE"})
    position = Position(latitude=point["latitude"], longitude=point["longitude"])
    if not exact:
        position = Position(latitude=round(position.latitude, 2), longitude=round(position.longitude, 2))
    customer = await db.get(User, quote.customer_id)
    warnings = list(offer.details.get("criteria_warnings", []))
    if provider.accept_any_request:
        warnings = [warning for warning in warnings if warning == "price_outside_range"]
    elif not in_search_radius(presence, point["latitude"], point["longitude"]):
        warnings.append("outside_evaluator_radius")
    return SearchRequest(id=offer.id, source="checkout", customer_name=short_name(customer.full_name),
                         vehicle=quote.details.get("vehicle_description") or "Evaluación de vehículo",
                         position=position, approximate=not exact,
                         location_label="Zona aproximada del cliente" if not exact else "Punto de encuentro del cliente",
                         distance_meters=round(great_circle_meters((presence.latitude, presence.longitude), (position.latitude, position.longitude))),
                         criteria_warnings=warnings,
                         amount_minor=quote.price["provider_net_minor"], currency=quote.price["currency"],
                         notified_at=offer.notified_at, expires_at=offer.expires_at,
                         selection=RequestSelection(
                             service_name=service_name, vehicle_class=vehicle_class, modality=quote.details["modality"],
                             timing=quote.timing, starts_at=booking_quote.starts_at, timezone=timezone,
                             duration_minutes=int((booking_quote.ends_at - booking_quote.starts_at).total_seconds() // 60),
                             extras=quote.details.get("extras", []),
                         ))


async def snapshot(db: AsyncSession, user_id: UUID, session_id: UUID) -> Snapshot:
    await authorize_session(db, user_id, session_id)
    presence = await db.get(SearchPresence, user_id, populate_existing=True)
    result = Snapshot(server_time=now())
    if not presence or presence.session_id != session_id:
        return result
    result.search_id = presence.search_id
    result.position = Position(latitude=presence.latitude, longitude=presence.longitude)
    result.active = is_active(presence, session_id)
    result.assignment = await current_assignment(db, presence)
    if not result.active:
        return result
    provider = await db.scalar(published_providers().where(Provider.evaluator_id == user_id))
    if provider is None:
        result.active = False
        return result
    result.accept_any_request = provider.accept_any_request
    records = (await db.execute(search_offer_records(user_id).where(
        Provider.id == provider.id, Checkout.status == "searching", CheckoutOffer.status == "offered",
        CheckoutOffer.expires_at > now(), CheckoutOffer.notified_at.is_not(None),
        # The roaming evaluator inbox is for immediate home visits, not company-managed appointments.
    ).order_by(CheckoutOffer.notified_at.desc(), CheckoutOffer.id).limit(50))).all()
    for record in records:
        _, _, quote, *_ = record
        if quote.timing == "now" and quote.details["modality"] == "home":
            result.requests.append(await checkout_view(db, record, presence))
    result.requests.sort(key=lambda row: (row.distance_meters, row.expires_at, str(row.id)))
    result.requests = result.requests[:20]
    return result


async def ticket(db: AsyncSession, user_id: UUID, session_id: UUID) -> dict:
    await authorize_session(db, user_id, session_id)
    await db.execute(delete(SocketTicket).where(SocketTicket.expires_at < now()))
    await db.execute(delete(SocketTicket).where(SocketTicket.session_id == session_id, SocketTicket.scope == "evaluator"))
    token = token_urlsafe(32)
    db.add(SocketTicket(token_hash=digest(token), user_id=user_id, session_id=session_id,
                        expires_at=now() + timedelta(seconds=30)))
    return {"ticket": token, "expires_in": 30, "path": "/api/v1/evaluator/realtime"}


async def consume_ticket(db: AsyncSession, token: str) -> tuple[UUID, UUID]:
    if not 30 <= len(token) <= 100:
        raise HTTPException(401, detail={"code": "INVALID_SOCKET_TICKET"})
    record = await db.get(SocketTicket, digest(token), with_for_update=True)
    if not record or record.scope != "evaluator" or record.expires_at <= now():
        raise HTTPException(401, detail={"code": "INVALID_SOCKET_TICKET"})
    await authorize_session(db, record.user_id, record.session_id)
    identity = record.user_id, record.session_id
    await db.delete(record)
    return identity


async def accept(db: AsyncSession, user_id: UUID, session_id: UUID, request_id: UUID, search_id: UUID) -> Assignment:
    await authorize_session(db, user_id, session_id)
    presence = await db.get(SearchPresence, user_id)
    if presence and presence.session_id == session_id and presence.assignment and presence.assignment["request"]["id"] == str(request_id):
        cached = await current_assignment(db, presence)
        if cached:
            return cached
    if not is_active(presence, session_id) or presence.search_id != search_id:
        raise HTTPException(409, detail={"code": "SEARCH_NOT_ACTIVE"})
    await require_search_provider(db, user_id)
    if await evaluator_has_active_booking(db, user_id):
        raise HTTPException(409, detail={"code": "EVALUATOR_HAS_ACTIVE_BOOKING"})
    # Require an authorized, currently visible request before spending a routing request.
    current = await snapshot(db, user_id, session_id)
    expected_access_hash = (await db.get(AuthSession, session_id)).access_hash
    item = next((r for r in current.requests if r.id == request_id), None)
    if item is None:
        raise HTTPException(404, detail={"code": "REQUEST_UNAVAILABLE"})
    if item.source == "checkout":
        record = await checkout_record(db, user_id, request_id)
        if record is None:
            raise HTTPException(404, detail={"code": "REQUEST_UNAVAILABLE"})
        item = await checkout_view(db, record, presence, exact=True)
    origin = Position(latitude=presence.latitude, longitude=presence.longitude)
    await db.commit()  # Never hold row locks or a pool connection while calling the routing provider.
    route = await shortest_driving_route(origin, item.position)
    await db.get(User, user_id, with_for_update=True, populate_existing=True)
    await authorize_session(db, user_id, session_id)
    if (await db.get(AuthSession, session_id)).access_hash != expected_access_hash:
        raise HTTPException(401, detail={"code": "INVALID_SESSION"})
    presence = await db.get(SearchPresence, user_id, with_for_update=True, populate_existing=True)
    if presence and presence.session_id == session_id and presence.assignment and presence.assignment["request"]["id"] == str(request_id):
        cached = await current_assignment(db, presence)
        if cached:
            return cached
    if not is_active(presence, session_id) or presence.search_id != search_id:
        raise HTTPException(409, detail={"code": "SEARCH_NOT_ACTIVE"})
    if great_circle_meters((origin.latitude, origin.longitude), (presence.latitude, presence.longitude)) > 100:
        raise HTTPException(409, detail={"code": "ROUTE_ORIGIN_CHANGED"})
    # Existing checkout locks, payment authorization and calendar exclusion constraints remain authoritative.
    response = await fulfillment.respond(db, user_id, request_id, True, route=route.model_dump(mode="json"))
    result = Assignment(request=item, booking_id=response["booking_id"], status=response["status"], route=route, accepted_at=now())
    presence.active = False
    presence.assignment = result.model_dump(mode="json")
    audit(db, "realtime_request_accepted", user_id, request_id)
    await notify(db)
    return result


async def decline(db: AsyncSession, user_id: UUID, session_id: UUID, request_id: UUID, search_id: UUID) -> None:
    current = await snapshot(db, user_id, session_id)
    if not current.active or current.search_id != search_id:
        raise HTTPException(409, detail={"code": "SEARCH_NOT_ACTIVE"})
    request = next((row for row in current.requests if row.id == request_id), None)
    if request is None:
        raise HTTPException(404, detail={"code": "REQUEST_UNAVAILABLE"})
    await fulfillment.respond(db, user_id, request_id, False)
    await notify(db)
