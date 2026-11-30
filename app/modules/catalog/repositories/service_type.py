from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.models.service_type import ServiceType, VehicleClass


async def store_entry(
    db: AsyncSession, model: type[ServiceType] | type[VehicleClass], code: str, values: dict,
):
    statement = insert(model).values(code=code, **values)
    return await db.scalar(statement.on_conflict_do_update(
        index_elements=[model.code], set_=values,
    ).returning(model).execution_options(populate_existing=True))


def active_entries(model: type[ServiceType] | type[VehicleClass]):
    return select(model).where(model.active.is_(True))
