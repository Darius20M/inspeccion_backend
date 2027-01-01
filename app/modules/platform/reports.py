"""How the business is doing between two dates, on screen and as a spreadsheet."""
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import case, func, select
from starlette.concurrency import run_in_threadpool

from app.api.dependencies import Database
from app.modules.auth.repositories.authentication import audit
from app.modules.auth.services.authorization import PlatformAdmin, auth_ip_budget
from app.modules.bookings.models.booking import Booking
from app.modules.bookings.models.journey import BookingJourney
from app.modules.calendar.models.calendar_block import CalendarBlock
from app.modules.catalog.models.service_type import ServiceType
from app.modules.checkout.models.checkout import Checkout
from app.modules.companies.services.export import Sheet, workbook
from app.modules.inspections.models.inspection import Inspection
from app.modules.ledger.models.entry import PaymentEntry
from app.modules.payments.models.payment import Payment
from app.modules.payments.models.withdrawal import Withdrawal
from app.modules.platform.bookings import VEHICLE, Customer, joined
from app.modules.platform.withdrawals import withdrawal_status
from app.modules.pricing.models.rate import Quote
from app.modules.providers.models.provider import Provider
from app.modules.requests.models.inspection_request import InspectionRequest

router = APIRouter(tags=["platform administration"], dependencies=[Depends(auth_ip_budget)])
ZONE_NAME = "America/Santo_Domingo"
ZONE = ZoneInfo(ZONE_NAME)
MAX_DAYS = 366
MAX_ROWS = 20_000
CHARGES = ("capture", "cancellation_fee")
STATUSES = {"awaiting_assignment": "Por asignar", "confirmed": "Confirmada", "cancelled": "Cancelada"}
ACTORS = {"customer": "Cliente", "company": "Empresa", "evaluator": "Evaluador", "system": "Chequeao"}
WITHDRAWALS = {"pending": "Por enviar", "paid": "Enviado", "rejected": "Rechazado"}


def bounds(since: date, until: date) -> tuple[datetime, datetime]:
    if until < since or (until - since).days > MAX_DAYS:
        raise HTTPException(422, detail={"code": "REPORT_PERIOD_INVALID"})
    return datetime.combine(since, time(), ZONE), datetime.combine(until, time(), ZONE) + timedelta(days=1)


def local_day(column):
    return func.date(func.timezone(ZONE_NAME, column))


def minutes(start, end):
    return func.avg(func.extract("epoch", end - start) / 60)


async def report(db: Database, since: date, until: date) -> dict:
    start, end = bounds(since, until)
    during = (PaymentEntry.created_at >= start, PaymentEntry.created_at < end)
    day = local_day(PaymentEntry.created_at)
    charged = func.sum(case((PaymentEntry.kind.in_(CHARGES), PaymentEntry.amount_minor), else_=0))
    refunded = func.sum(case((PaymentEntry.kind == "refund", PaymentEntry.amount_minor), else_=0))
    income: dict[str, dict] = {}
    for at, currency, paid, returned, kept in await db.execute(
        select(day, Payment.currency, charged, refunded, func.sum(PaymentEntry.platform_minor))
        .join(Payment, Payment.checkout_id == PaymentEntry.checkout_id).where(*during).group_by(day, Payment.currency)
    ):
        group = income.setdefault(currency, {"currency": currency, "charged_minor": 0, "refunded_minor": 0, "platform_minor": 0, "days": {}})
        group["charged_minor"] += int(paid)
        group["refunded_minor"] += int(returned)
        group["platform_minor"] += int(kept)
        group["days"][at] = int(paid) - int(returned)
    dates = [since + timedelta(days=offset) for offset in range((until - since).days + 1)]

    done_day, cancelled_day = local_day(Inspection.submitted_at), local_day(InspectionRequest.cancelled_at)
    done_during = (Inspection.submitted_at >= start, Inspection.submitted_at < end)
    cancelled_during = (InspectionRequest.cancelled_at >= start, InspectionRequest.cancelled_at < end)
    done = dict((await db.execute(select(done_day, func.count()).where(*done_during).group_by(done_day))).tuples().all())
    cancelled = dict((await db.execute(select(cancelled_day, func.count()).where(*cancelled_during).group_by(cancelled_day))).tuples().all())
    actor = InspectionRequest.cancelled_by_kind
    who = dict((await db.execute(select(actor, func.count()).where(*cancelled_during).group_by(actor))).tuples().all())
    reason = func.coalesce(InspectionRequest.cancellation_reason, "Sin motivo")
    reasons = await db.execute(select(reason, func.count()).where(*cancelled_during).group_by(reason)
                               .order_by(func.count().desc(), reason).limit(5))
    services = await db.execute(joined(ServiceType.name, func.count()).where(*done_during).group_by(ServiceType.name)
                                .order_by(func.count().desc(), ServiceType.name).limit(5))
    people = await db.execute(joined(CalendarBlock.evaluator_id, func.max(Booking.evaluator_name), func.count()).where(*done_during)
                              .group_by(CalendarBlock.evaluator_id).order_by(func.count().desc(), CalendarBlock.evaluator_id).limit(5))
    assign = await db.scalar(select(minutes(InspectionRequest.created_at, Booking.confirmed_at)).select_from(InspectionRequest)
                             .join(Booking, Booking.request_id == InspectionRequest.id)
                             .where(Booking.confirmed_at >= start, Booking.confirmed_at < end))
    travel = await db.scalar(select(minutes(BookingJourney.departed_at, BookingJourney.arrived_at))
                             .where(BookingJourney.arrived_at >= start, BookingJourney.arrived_at < end, BookingJourney.departed_at.is_not(None)))
    inspect = await db.scalar(select(minutes(Inspection.started_at, Inspection.submitted_at)).where(*done_during))
    unanswered = await db.scalar(select(func.count()).select_from(Checkout).where(
        Checkout.status == "unfulfilled", Checkout.created_at >= start, Checkout.created_at < end))
    requested = await db.scalar(select(func.count()).select_from(InspectionRequest).where(
        InspectionRequest.created_at >= start, InspectionRequest.created_at < end))
    return {
        "since": since, "until": until, "requested": requested, "done": sum(done.values()), "cancelled": sum(cancelled.values()),
        "unanswered": unanswered,
        "income": [{**group, "days": [{"date": at, "amount_minor": group["days"].get(at, 0)} for at in dates]}
                   for _, group in sorted(income.items())],
        "activity": [{"date": at, "done": done.get(at, 0), "cancelled": cancelled.get(at, 0)} for at in dates],
        "cancelled_by": [{"kind": kind, "count": who[kind]} for kind in ACTORS if kind in who],
        "reasons": [{"reason": text, "count": count} for text, count in reasons],
        "services": [{"name": name, "count": count} for name, count in services],
        "evaluators": [{"id": person, "name": name, "count": count} for person, name, count in people],
        "minutes": {key: round(float(value)) if value is not None else None
                    for key, value in (("assign", assign), ("travel", travel), ("inspect", inspect))},
    }


@router.get("/admin/control/reports")
async def read_report(since: date, until: date, db: Database, identity: PlatformAdmin):
    return await report(db, since, until)


def stamp(value: datetime | None) -> str:
    return value.astimezone(ZONE).strftime("%d/%m/%Y %H:%M") if value else ""


async def sheets(db: Database, since: date, until: date) -> list[Sheet]:
    start, end = bounds(since, until)
    summary = await report(db, since, until)
    incomes = {group["currency"]: {entry["date"]: entry["amount_minor"] for entry in group["days"]} for group in summary["income"]}
    days = Sheet("Por día", ["Fecha", "Evaluaciones", "Cancelaciones", *(f"Cobrado neto ({currency})" for currency in incomes)],
                 [[entry["date"].strftime("%d/%m/%Y"), str(entry["done"]), str(entry["cancelled"]),
                   *(values[entry["date"]] / 100 for values in incomes.values())] for entry in summary["activity"]],
                 [12, 14, 14, *(22 for _ in incomes)])
    bookings = Sheet("Citas", ["Fecha de la cita", "Cliente", "Vehículo", "Servicio", "Proveedor", "Evaluador", "Estado", "Canceló",
                               "Motivo", "Moneda", "Precio"], [], [18, 24, 26, 20, 24, 24, 14, 12, 30, 9, 14])
    for request, quote, customer, vehicle, service, evaluator, progress in await db.execute(
        joined(InspectionRequest, Quote, Customer.full_name, VEHICLE, ServiceType.name, Booking.evaluator_name, Inspection.status)
        .where(Quote.starts_at >= start, Quote.starts_at < end).order_by(Quote.starts_at, InspectionRequest.id).limit(MAX_ROWS)
    ):
        bookings.rows.append([
            stamp(quote.starts_at), customer, vehicle or "", service, request.provider_name or "", evaluator or "",
            "Terminada" if progress == "submitted" and request.status == "confirmed" else STATUSES.get(request.status, request.status),
            ACTORS.get(request.cancelled_by_kind or "", ""), request.cancellation_reason or "", quote.currency, quote.total_minor / 100])
    charges = Sheet("Cobros", ["Fecha", "Movimiento", "Proveedor", "Moneda", "Monto", "Proveedor recibe", "Chequeao recibe", "Impuestos",
                               "Pasarela"], [], [18, 22, 26, 9, 14, 18, 18, 14, 14])
    names = {"capture": "Cobro", "cancellation_fee": "Cargo por cancelar", "refund": "Reembolso"}
    for entry, currency, provider in await db.execute(
        select(PaymentEntry, Payment.currency, Provider.display_name).join(Payment, Payment.checkout_id == PaymentEntry.checkout_id)
        .outerjoin(Provider, Provider.id == Payment.provider_id)
        .where(PaymentEntry.kind.in_(names), PaymentEntry.created_at >= start, PaymentEntry.created_at < end)
        .order_by(PaymentEntry.created_at, PaymentEntry.checkout_id).limit(MAX_ROWS)
    ):
        sign = -1 if entry.kind == "refund" else 1
        charges.rows.append([stamp(entry.created_at), names[entry.kind], provider or "", currency, sign * entry.amount_minor / 100,
                             entry.provider_minor / 100, entry.platform_minor / 100, entry.tax_minor / 100, entry.processing_minor / 100])
    payouts = Sheet("Retiros", ["Fecha", "Persona o empresa", "Banco", "Cuenta", "Estado", "Referencia", "Moneda", "Pedido", "Comisión",
                                "Enviado"], [], [18, 26, 22, 12, 12, 20, 9, 14, 14, 14])
    for row, provider in await db.execute(
        select(Withdrawal, Provider.display_name).join(Provider, Provider.id == Withdrawal.provider_id)
        .where(Withdrawal.created_at >= start, Withdrawal.created_at < end).order_by(Withdrawal.created_at, Withdrawal.id).limit(MAX_ROWS)
    ):
        state = withdrawal_status(row)
        payouts.rows.append([stamp(row.created_at), provider, row.bank, f"•••• {row.last4}", WITHDRAWALS[state], row.reference or "",
                             row.currency, row.gross_minor / 100, row.fee_minor / 100,
                             (row.gross_minor - row.fee_minor) / 100 if state == "paid" else 0.0])
    return [days, bookings, charges, payouts]


@router.get("/admin/control/reports/file")
async def download_report(since: date, until: date, db: Database, identity: PlatformAdmin):
    content = await run_in_threadpool(workbook, await sheets(db, since, until))
    audit(db, "report_downloaded", identity.user.id)
    return Response(content, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={
        "Cache-Control": "private, no-store", "Content-Disposition": f'attachment; filename="chequeao-{since}-a-{until}.xlsx"'})
