from datetime import datetime
from typing import Annotated

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import DateTime, String
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.api.dependencies import Database
from app.core.security import now
from app.db.base import Base
from app.modules.auth.schemas.authentication import Input


class PlatformSetting(Base):
    __tablename__ = "platform_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


MODULES = {
    "evaluator_search": ("evaluator", "Búsqueda en vivo", "Permite iniciar búsquedas y aceptar nuevas solicitudes inmediatas."),
    "evaluator_agenda": ("evaluator", "Agenda de oportunidades", "Permite consultar y aceptar nuevas solicitudes agendadas."),
    "customer_booking": ("customer", "Nuevas reservas", "Permite cotizar y crear reservas nuevas. Las reservas existentes siguen accesibles."),
    "company_team": ("company", "Gestión de equipo", "Permite invitar, reenviar invitaciones y editar membresías de empresa."),
}


class PayoutCriteria(Input):
    minimum_dop_minor: Annotated[int, Field(strict=True, ge=0, le=100_000_000)] = 0
    reconciliation_age_days: Annotated[int, Field(strict=True, ge=0, le=90)] = 0
    evaluator_fee_bps: Annotated[int, Field(strict=True, ge=0, le=2_000)] = 300
    # Chequeao already takes its commission from each appointment of a company.
    company_fee_bps: Annotated[int, Field(strict=True, ge=0, le=2_000)] = 0
    required_evaluations: Annotated[int, Field(strict=True, ge=0, le=200)] = 15

    def fee(self, amount: int, *, company: bool = False) -> int:
        return (amount * (self.company_fee_bps if company else self.evaluator_fee_bps) + 5_000) // 10_000


async def setting(db: AsyncSession, key: str) -> dict:
    row = await db.get(PlatformSetting, key)
    return row.value if row else {}


async def save_setting(db: AsyncSession, key: str, value: dict) -> None:
    insert_value = insert(PlatformSetting).values(key=key, value=value, updated_at=now())
    await db.execute(insert_value.on_conflict_do_update(
        index_elements=[PlatformSetting.key],
        set_={"value": insert_value.excluded.value, "updated_at": insert_value.excluded.updated_at},
    ))


async def ensure_module(db: AsyncSession, key: str) -> None:
    if not (await setting(db, f"module:{key}")).get("enabled", True):
        raise HTTPException(503, detail={"code": "MODULE_DISABLED", "module": key})


def require_module(key: str):
    async def check_module(db: Database) -> None:
        await ensure_module(db, key)

    return check_module


async def payout_criteria(db: AsyncSession) -> PayoutCriteria:
    return PayoutCriteria.model_validate(await setting(db, "criteria:payout"))
