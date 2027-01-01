from datetime import timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import now
from app.modules.auth.services.otp import enqueue
from app.modules.catalog.models.service_type import ServiceType
from app.modules.checkout.models.checkout import Checkout
from app.modules.customers.models.customer import CustomerAlertSettings
from app.modules.customers.schemas.customer import AlertChoices
from app.modules.payments.models.payment import Payment
from app.modules.pricing.models.rate import ProviderRate, Quote
from app.modules.requests.models.inspection_request import InspectionRequest
from app.modules.users.models.user import User


async def read_choices(db: AsyncSession, user_id: UUID) -> AlertChoices:
    row = await db.get(CustomerAlertSettings, user_id)
    return AlertChoices(muted=row.muted, email_reports=row.email_reports) if row else AlertChoices()


async def save_choices(db: AsyncSession, user_id: UUID, data: AlertChoices) -> AlertChoices:
    values = {"muted": sorted(set(data.muted)), "email_reports": data.email_reports}
    await db.execute(insert(CustomerAlertSettings).values(user_id=user_id, **values).on_conflict_do_update(
        index_elements=[CustomerAlertSettings.user_id], set_=values))
    return AlertChoices(**values)


async def email_report(db: AsyncSession, request_id: UUID) -> None:
    """For whoever asked for it: the report is ready and what was charged."""
    settings = get_settings()
    if not (settings.mail_encryption_key and settings.smtp_from):
        return
    row = (await db.execute(
        select(User, ServiceType.name, Payment).select_from(InspectionRequest).join(Quote, Quote.id == InspectionRequest.quote_id)
        .join(ProviderRate, ProviderRate.id == Quote.rate_id).join(ServiceType, ServiceType.id == ProviderRate.service_type_id)
        .join(User, User.id == Quote.customer_id).join(CustomerAlertSettings, CustomerAlertSettings.user_id == User.id)
        .outerjoin(Checkout, Checkout.request_id == InspectionRequest.id).outerjoin(Payment, Payment.checkout_id == Checkout.id)
        .where(InspectionRequest.id == request_id, CustomerAlertSettings.email_reports.is_(True), User.active.is_(True),
               User.email_verified_at.is_not(None)))).tuples().one_or_none()
    if row is None:
        return
    user, service, payment = row
    charge = (f"\nCobramos {payment.currency} {payment.captured_minor / 100:,.2f} a tu método de pago.\n"
              if payment and payment.status == "captured" and payment.captured_minor else "")
    enqueue(db, user.email, "Tu informe está listo",
            f"Hola, {user.full_name}.\n\nYa puedes ver tu informe de {service} en CHEQUEAO.\n{charge}\n"
            "El informe y el comprobante están en Perfil, Historial e informes. "
            "Puedes apagar este correo en Notificaciones, Elegir avisos.", now() + timedelta(days=2))
