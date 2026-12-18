from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, ForeignKey, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Center(Base):
    __tablename__ = "centers"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    provider_id: Mapped[UUID] = mapped_column(ForeignKey("providers.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    address: Mapped[str] = mapped_column(String(240))
    entrance_instructions: Mapped[str | None] = mapped_column(String(240))
    public_entrance_instructions: Mapped[str | None] = mapped_column(String(240))
    latitude: Mapped[float]
    longitude: Mapped[float]
    capacity: Mapped[int]
    hours: Mapped[list[dict]] = mapped_column(JSONB)
    active: Mapped[bool]

    __table_args__ = (
        CheckConstraint("capacity BETWEEN 1 AND 100", name="ck_center_capacity"),
        CheckConstraint("latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180",
                        name="ck_center_coordinates"),
    )


class CenterService(Base):
    __tablename__ = "center_services"

    center_id: Mapped[UUID] = mapped_column(ForeignKey("centers.id", ondelete="CASCADE"), primary_key=True)
    service_type_id: Mapped[UUID] = mapped_column(ForeignKey("service_types.id"), primary_key=True)
