"""Search written as people talk: names, vehicles, plates and what happened."""
import unicodedata
from collections.abc import Iterable
from datetime import datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.support_case import BookingSupportCase
from app.modules.catalog.models.service_type import ServiceType
from app.modules.companies.models.company import Company
from app.modules.evaluators.models.evaluator import EvaluatorIdentityDocument, EvaluatorProfile
from app.modules.platform.bookings import CASE_AUTHOR, VEHICLE, Customer, booking_rows, fold, joined_cases, matches
from app.modules.pricing.models.rate import Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.users.models.user import User, UserRole
from app.modules.vehicles.models.vehicle import CustomerVehicle

ZONE = ZoneInfo("America/Santo_Domingo")
IGNORED = {"a", "al", "con", "de", "del", "el", "en", "la", "las", "los", "le", "lo", "mi", "me", "no", "o", "por", "para",
           "que", "se", "su", "un", "una", "y", "es", "esta", "este", "hizo", "fue", "falta", "faltan", "sin"}
# Word beginnings that say what the person is looking for.
INTENTS = {
    "cancel": "cancelled", "hoy": "today", "ayer": "yesterday", "cita": "bookings", "reserva": "bookings",
    "inspeccion": "bookings", "consulta": "cases", "soporte": "cases", "respond": "open", "abierta": "open",
    "evaluador": "evaluators", "cliente": "customers", "administrador": "admins", "empresa": "companies",
    "document": "documents", "suspend": "suspended", "verificar": "queue", "pendiente": "pending",
}


def normalize(value: str) -> str:
    plain = unicodedata.normalize("NFD", value.lower())
    return "".join(char if char.isalnum() or char in "@.+-_" else " " for char in plain
                   if unicodedata.category(char) != "Mn")


def read(text: str) -> tuple[set[str], list[str], bool]:
    raw = normalize(text).split()
    intents, words = set(), []
    for word in raw:
        intent = next((value for start, value in INTENTS.items() if word.startswith(start)), None)
        if intent:
            intents.add(intent)
        elif word not in IGNORED:
            words.append(word)
    return intents, words[:6], bool({"sin", "falta", "faltan"} & set(raw))


def day_bounds(intents: set[str]) -> tuple[datetime, datetime] | None:
    if not intents & {"today", "yesterday"}:
        return None
    today = datetime.combine(now().astimezone(ZONE).date(), time(), ZONE)
    start = today - timedelta(days=1) if "yesterday" in intents else today
    return start, start + timedelta(days=1)


def role_exists(code: str):
    return exists().where(UserRole.user_id == User.id, UserRole.role == code, UserRole.status == "active")


async def document_counts(db: AsyncSession, users: Iterable[UUID]) -> dict[UUID, int]:
    kinds = EvaluatorIdentityDocument
    rows = await db.execute(select(kinds.user_id, func.count()).where(kinds.user_id.in_(list(users))).group_by(kinds.user_id))
    return {user_id: count for user_id, count in rows}


async def people(db: AsyncSession, intents: set[str], words: list[str], missing: bool, limit: int) -> list[dict]:
    query = select(User, EvaluatorProfile).outerjoin(EvaluatorProfile, EvaluatorProfile.user_id == User.id)
    if words:
        plate = select(CustomerVehicle.owner_id).where(matches(words, CustomerVehicle.plate, CustomerVehicle.name))
        query = query.where(or_(matches(words, User.full_name, User.email, User.phone), User.id.in_(plate)))
    if intents & {"evaluators", "documents", "queue"}:
        query = query.where(EvaluatorProfile.user_id.is_not(None))
    if "customers" in intents:
        query = query.where(role_exists("CUSTOMER"))
    if "admins" in intents:
        query = query.where(role_exists("PLATFORM_ADMIN"))
    if "documents" in intents or "queue" in intents:
        sent = EvaluatorProfile.verification_submitted_at
        query = query.where(EvaluatorProfile.verification_required, EvaluatorProfile.status.in_(("pending", "rejected")),
                            sent.is_(None) if missing else sent.is_not(None))
    if "suspended" in intents:
        query = query.where(or_(~User.active, EvaluatorProfile.status == "suspended"))
    rows = (await db.execute(query.order_by(func.lower(User.full_name), User.id).limit(limit))).all()
    documents = await document_counts(db, [user.id for user, _ in rows])
    return [{"id": user.id, "full_name": user.full_name, "email": user.email, "active": user.active,
             "evaluator_status": profile.status if profile else None,
             "verification_required": bool(profile and profile.verification_required),
             "verification_submitted_at": profile.verification_submitted_at if profile else None,
             "documents": documents.get(user.id, 0)}
            for user, profile in rows]


async def bookings(db: AsyncSession, intents: set[str], words: list[str], limit: int) -> list[dict]:
    filters = []
    if words:
        filters.append(matches(words, Customer.full_name, Customer.email, Booking.evaluator_name,
                               InspectionRequest.provider_name, VEHICLE, ServiceType.name))
    when = Quote.starts_at
    if "cancelled" in intents:
        filters.append(InspectionRequest.status == "cancelled")
        when = InspectionRequest.cancelled_at
    if bounds := day_bounds(intents):
        filters += [when >= bounds[0], when < bounds[1]]
    return await booking_rows(db, *filters, order=(when.desc(), InspectionRequest.id), limit=limit)


async def cases(db: AsyncSession, intents: set[str], words: list[str], missing: bool, limit: int) -> list[dict]:
    query = joined_cases(CASE_AUTHOR, VEHICLE)
    if words:
        query = query.where(matches(words, CASE_AUTHOR, Customer.full_name, VEHICLE, BookingSupportCase.description))
    if "pending" in intents or ("open" in intents and missing):
        query = query.where(BookingSupportCase.resolved_at.is_(None))
    if bounds := day_bounds(intents):
        query = query.where(BookingSupportCase.created_at >= bounds[0], BookingSupportCase.created_at < bounds[1])
    rows = await db.execute(query.order_by(BookingSupportCase.created_at.desc(), BookingSupportCase.id).limit(limit))
    return [{"id": case.id, "category": case.category, "description": case.description, "created_at": case.created_at,
             "resolved_at": case.resolved_at, "author_name": author, "vehicle": vehicle}
            for case, author, vehicle in rows]


async def companies(db: AsyncSession, intents: set[str], words: list[str], limit: int) -> list[dict]:
    query = select(Company)
    if words:
        query = query.where(matches(words, Company.brand_name, Company.legal_name))
    if "suspended" in intents:
        query = query.where(Company.status == "suspended")
    if "pending" in intents:
        query = query.where(Company.status == "pending")
    rows = await db.scalars(query.order_by(fold(Company.brand_name), Company.id).limit(limit))
    return [{"id": row.id, "brand_name": row.brand_name, "legal_name": row.legal_name, "status": row.status} for row in rows]


async def search(db: AsyncSession, text: str, limit: int = 5, areas: list[str] | None = None) -> dict:
    """Only what the administrator may open. Without areas, everything."""
    def can(*names: str) -> bool:
        return areas is None or not set(names).isdisjoint(areas)

    intents, words, missing = read(text)
    empty = {"people": [], "bookings": [], "cases": [], "companies": []}
    if not intents and not words:
        return empty
    about_people = bool(intents & {"evaluators", "customers", "admins", "documents", "queue"})
    about_cases = bool(intents & {"cases", "open"})
    about_companies = "companies" in intents
    about_bookings = bool(intents & {"bookings", "cancelled"}) or (
        bool(intents & {"today", "yesterday"}) and not about_cases)
    narrowed = about_people or about_cases or about_companies or about_bookings
    if can("people", "support") and (about_people or (words and not about_cases and not about_companies)
                                     or (not narrowed and "suspended" in intents)):
        empty["people"] = await people(db, intents, words, missing, limit)
    if can("bookings", "payments", "support") and (about_bookings or (words and not narrowed)):
        empty["bookings"] = await bookings(db, intents, words, limit)
    if can("support") and (about_cases or (words and not narrowed)):
        empty["cases"] = await cases(db, intents, words, missing, limit)
    if can("companies") and (about_companies or (words and not narrowed)
                             or (not narrowed and intents & {"suspended", "pending"})):
        empty["companies"] = await companies(db, intents, words, limit)
    return empty
