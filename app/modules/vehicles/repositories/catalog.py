import re
import unicodedata
from uuid import UUID

from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.models.service_type import VehicleClass
from app.modules.vehicles.models.vehicle import VehicleModel


def published_models():
    return select(VehicleModel, VehicleClass).join(
        VehicleClass, VehicleClass.code == VehicleModel.category_code,
    ).where(VehicleClass.active.is_(True))


async def model_page(db: AsyncSession, query: str, after: UUID | None, limit: int):
    normalized = unicodedata.normalize("NFKD", query).encode("ascii", errors="ignore").decode("ascii").lower()
    terms = re.findall(r"[a-z0-9]+", normalized)
    order = (VehicleModel.priority, VehicleModel.make, VehicleModel.model, VehicleModel.id)
    statement = published_models().where(*(VehicleModel.search_text.contains(term) for term in terms))
    if after:
        cursor = await db.get(VehicleModel, after)
        if not cursor:
            return []
        statement = statement.where(tuple_(*order) > tuple_(cursor.priority, cursor.make, cursor.model, cursor.id))
    return (await db.execute(statement.order_by(*order).limit(limit))).all()
