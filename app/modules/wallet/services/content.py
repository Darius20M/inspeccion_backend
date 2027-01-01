"""What each card says. Apple and Google draw the same content, each with its own layout."""
import hashlib
import json
import re
from collections import Counter
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from starlette.concurrency import run_in_threadpool

from app.core.config import get_settings
from app.core.security import now
from app.integrations.storage import client as storage
from app.modules.bookings.models.booking import Booking
from app.modules.catalog.models.service_type import VehicleClass
from app.modules.checkout.models.checkout import Checkout, CheckoutQuote
from app.modules.checkout.repositories.activity_vehicles import checkout_vehicle
from app.modules.checkout.repositories.customer_confirmation import awaiting_customer_confirmation
from app.modules.inspections.models.inspection import Inspection
from app.modules.inspections.services.care import care_plan, share_code
from app.modules.inspections.services.inspection import get_latest_report
from app.modules.markets.models.market import Market
from app.modules.pricing.models.rate import ProviderRate, Quote
from app.modules.pricing.repositories.rate import public_rates
from app.modules.providers.models.provider import Provider
from app.modules.providers.repositories.provider import published_providers
from app.modules.providers.services.public_profile import public_profile
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.requests.repositories.inspection_request import request_records
from app.modules.users.models.user import User
from app.modules.vehicles.models.vehicle import VehicleModel
from app.modules.wallet.models.wallet import WalletPass
from app.modules.wallet.services.art import Art, decoded
from app.modules.wallet.services.tokens import qr_token

MONTHS = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
DASH = "—"


@dataclass(frozen=True)
class Link:
    title: str
    detail: str
    url: str


@dataclass(frozen=True)
class Content:
    kind: str  # vehicle, evaluator or company
    name: str
    subtitle: str
    header: tuple[str, str]
    fields: tuple[tuple[str, str], ...]
    scan: str
    code_url: str | None
    art: Art
    links: tuple[Link, ...] = ()
    details: tuple[tuple[str, str], ...] = ()
    retired: str | None = None

    def digest(self) -> str:
        values = asdict(self)
        picture = values["art"].pop("picture")
        values["picture"] = hashlib.sha256(picture).hexdigest() if picture else None
        return hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest()


def web(path: str) -> str:
    return str(get_settings().wallet_web_origin).rstrip("/") + path


def short_date(value: datetime, zone: str, *, year: bool = False) -> str:
    local, today = value.astimezone(ZoneInfo(zone)), now().astimezone(ZoneInfo(zone))
    text = f"{local.day} {MONTHS[local.month - 1]}"
    return f"{text} {local.year}" if year or local.year != today.year and abs((local - today).days) > 183 else text


def retire(content: Content, reason: str) -> Content:
    """The same card without anything to read or scan: the phone may keep it for years."""
    return replace(content, header=(content.header[0], DASH), fields=tuple((label, DASH) for label, _ in content.fields),
                   code_url=None, links=(), details=(), retired=reason, art=replace(content.art, retired=True))


def vehicle_name(description: str | None, make: str | None, model: str | None, category: str) -> tuple[str, str]:
    """"Toyota Corolla Cross 2024 · Gris" -> ("Corolla Cross", "Toyota · 2024")."""
    text = re.split(r"\s+[·–—|]\s+", (description or "").strip(), maxsplit=1)[0]
    found = re.search(r"\s+((?:18|19|20)\d{2})$", text)
    year = found.group(1) if found else None
    if make and model:
        return model, " · ".join(filter(None, (make, year)))
    plain = text[:found.start()] if found else text
    return plain or category, year or category if plain else "Tu vehículo"


def vehicle_rows(owner_id: UUID):
    reservation = aliased(Checkout)
    return (
        request_records().with_only_columns(
            Inspection, Booking, CheckoutQuote.details["vehicle_description"].as_string(), VehicleModel, VehicleClass.name,
            Market.timezone,
        ).join(Inspection, Inspection.booking_id == Booking.id)
        .outerjoin(reservation, reservation.request_id == Booking.request_id)
        .outerjoin(CheckoutQuote, CheckoutQuote.id == reservation.id)
        .outerjoin(VehicleModel, checkout_vehicle())
        .outerjoin(VehicleClass, VehicleClass.code == VehicleModel.category_code)
        .join(Provider, Provider.id == ProviderRate.provider_id)
        .join(Market, Market.id == Provider.market_id)
        .join(User, and_(User.id == Quote.customer_id, User.active.is_(True)))
        .where(Quote.customer_id == owner_id, Inspection.status == "submitted", InspectionRequest.status == "confirmed",
               ~awaiting_customer_confirmation(InspectionRequest.id))
        .order_by(Inspection.submitted_at.desc(), Inspection.id.desc())
    )


def same_vehicle(card: WalletPass):
    return Inspection.vin == card.vin if card.vin else Inspection.id == card.inspection_id


async def current_report(db: AsyncSession, card: WalletPass):
    """The newest sealed report of the vehicle, with everything the card needs around it."""
    for row in (await db.execute(vehicle_rows(card.owner_id).where(same_vehicle(card)).limit(5))).all():
        report = await get_latest_report(db, row[0].id)
        if report is not None and report.status == "ready":
            return row, report
    return None


async def catalog_photo(key: str | None) -> bytes | None:
    if not key:
        return None
    try:
        return await run_in_threadpool(storage.read_image, storage.project_prefix() + key)
    except (storage.StorageUnavailable, storage.ObjectMissing, ValueError):
        return None


async def vehicle_content(db: AsyncSession, card: WalletPass) -> Content:
    found = await current_report(db, card)
    if found is None:
        empty = Content("vehicle", "Tu vehículo", "CHEQUEAO", ("Conformidad", DASH),
                        (("Último informe", DASH), ("Próximo cuidado", DASH), ("Pendientes", DASH)), "Ver informe", None, Art("vehicle"))
        return retire(empty, "El código ya no abre el informe")
    (inspection, booking, description, model, category, zone), report = found
    name, subtitle = vehicle_name(description, model and model.make, model and model.model, inspection.vehicle_class_name)
    results = Counter(answer.get("value") for answer in inspection.answers.values())
    rated = results["pass"] + results["fail"]
    plan = await care_plan(db, inspection)
    pending = [item for item in plan.items if item.resolved_at is None]
    due = min((item.due_at for item in pending), default=None)
    care = "Al día" if due is None else "Vencido" if due <= now() else short_date(due, zone)
    sealed = short_date(report.ready_at, zone, year=True)
    details = [("Kilometraje", f"{inspection.odometer_km:,} km")] if inspection.odometer_km is not None else []
    details += [("Evaluado por", booking.evaluator_name), ("Sello del informe", f"{share_code(report)} · {sealed}")]
    if inspection.vin:
        details.append(("VIN", "•••• " + inspection.vin[-4:]))
    details.append(("Quien escanee el código", "Ve el informe sin el VIN completo. Puedes retirar la tarjeta desde Mis vehículos."))
    address = web(f"/v/{qr_token(card.id)}")
    content = Content(
        kind="vehicle", name=name, subtitle=subtitle,
        header=("Conformidad", f"{round(results['pass'] / rated * 100)}%" if rated else DASH),
        fields=(("Último informe", short_date(inspection.submitted_at, zone)), ("Próximo cuidado", care), ("Pendientes", str(len(pending)))),
        scan="Ver informe", code_url=address,
        art=Art("vehicle", category=category or inspection.vehicle_class_name, picture=await catalog_photo(model and model.photo_key)),
        links=(Link("Ver el informe", "Abre el informe sellado", address),
               Link("Plan de cuidado", ", ".join(item.label for item in pending[:2]) or "Sin pendientes", web(f"/cuidado/{booking.id}")),
               Link("Buscar un taller", "Talleres aliados cerca de ti", web(f"/talleres/{booking.id}")),
               Link("Solicitar una evaluación", "Para este vehículo", web("/solicitar-ahora"))),
        details=tuple(details),
    )
    return retire(content, "El código ya no abre el informe") if card.revoked_at else content


def initials(name: str) -> str:
    return "".join(part[0] for part in name.split()[:2]).upper() or "C"


async def provider_content(db: AsyncSession, card: WalletPass) -> Content:
    provider = await db.get(Provider, card.provider_id)
    published = await db.scalar(published_providers().where(Provider.id == card.provider_id)) is not None
    profile = await public_profile(db, provider)
    company = provider.company_id is not None
    city = profile.city or (await db.get(Market, provider.market_id)).name
    fields = [("Ciudad", city), ("Inspecciones", f"{profile.completed_inspections:,}")]
    if company:
        modalities = set(await db.scalars(provider_modalities(provider.id)))
        if modalities:
            fields.append(("Modalidad", "Ambas" if len(modalities) > 1 else "Centro" if "center" in modalities else "Domicilio"))
    elif profile.experience_years:
        fields.append(("Experiencia", "1 año" if profile.experience_years == 1 else f"{profile.experience_years} años"))
    reviews = "1 reseña" if profile.rating_count == 1 else f"{profile.rating_count:,} reseñas"
    address = web(f"/p/{qr_token(card.id)}")
    kind = "company" if company else "evaluator"
    content = Content(
        kind=kind, name=provider.display_name, subtitle="Empresa verificada" if company else "Verificado por CHEQUEAO",
        header=(reviews, f"{profile.rating:.1f} ★") if profile.rating is not None else ("Calificación", "Nuevo"),
        fields=tuple(fields), scan="Ver perfil", code_url=address,
        art=Art(kind, picture=None if company else decoded(profile.photo), initials=initials(provider.display_name)),
        links=(Link("Ver perfil", "Reseñas, experiencia y servicios", address),),
    )
    return content if published and not card.revoked_at else retire(content, "El código ya no abre el perfil")


def provider_modalities(provider_id: UUID):
    return public_rates(ProviderRate.provider_id == provider_id).with_only_columns(ProviderRate.modality).distinct()


async def card_content(db: AsyncSession, card: WalletPass) -> Content:
    return await (vehicle_content if card.kind == "vehicle" else provider_content)(db, card)
