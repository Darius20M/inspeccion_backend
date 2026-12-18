from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.repositories.authentication import audit
from app.modules.catalog.models.service_type import ServiceType
from app.modules.centers.models.center import Center, CenterService
from app.modules.centers.schemas.center import CenterInput, CenterView


def center_view(row: Center, ids: list[UUID], *, public: bool = False) -> CenterView:
    return CenterView(
        id=row.id, provider_id=row.provider_id, name=row.name, address=row.address,
        entrance_instructions=None if public else row.entrance_instructions,
        public_entrance_instructions=row.public_entrance_instructions,
        latitude=row.latitude, longitude=row.longitude, capacity=row.capacity, hours=row.hours,
        service_type_ids=ids, active=row.active,
    )


async def center_views(db: AsyncSession, rows: list[Center], *, public: bool = False) -> list[CenterView]:
    if not rows:
        return []
    ids = {row.id: [] for row in rows}
    query = select(CenterService.center_id, CenterService.service_type_id).where(CenterService.center_id.in_(ids))
    if public:
        query = query.join(ServiceType).where(ServiceType.active.is_(True))
    for center_id, service_id in await db.execute(query.order_by(CenterService.service_type_id)):
        ids[center_id].append(service_id)
    return [center_view(row, ids[row.id], public=public) for row in rows if ids[row.id] or not public]


async def save_center(
    db: AsyncSession, provider_id: UUID, data: CenterInput, actor_id: UUID, center_id: UUID | None = None,
) -> CenterView:
    row = await db.get(Center, center_id) if center_id else None
    if center_id and (row is None or row.provider_id != provider_id):
        raise HTTPException(404, detail={"code": "CENTER_NOT_FOUND"})
    requested = set(data.service_type_ids)
    service_ids = set((await db.scalars(select(ServiceType.id).where(ServiceType.id.in_(requested)))).all())
    if service_ids != requested:
        raise HTTPException(422, detail={"code": "UNKNOWN_CENTER_SERVICE"})
    values = data.model_dump(mode="json", exclude={"service_type_ids"})
    if row is None:
        row = Center(provider_id=provider_id, **values)
        db.add(row)
        await db.flush()
    else:
        for instructions in ("entrance_instructions", "public_entrance_instructions"):
            if instructions not in data.model_fields_set:
                values.pop(instructions)
        for name, value in values.items():
            setattr(row, name, value)
        await db.execute(delete(CenterService).where(CenterService.center_id == row.id))
    db.add_all(CenterService(center_id=row.id, service_type_id=service_id) for service_id in requested)
    audit(db, "center_updated", actor_id, row.id)
    return center_view(row, sorted(requested))
