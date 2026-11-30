from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ServiceType(Base):
    __tablename__ = "service_types"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    code: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(String(500))
    default_duration_minutes: Mapped[int]
    active: Mapped[bool]

    __table_args__ = (
        CheckConstraint("default_duration_minutes BETWEEN 5 AND 480", name="ck_service_duration"),
    )


class VehicleClass(Base):
    __tablename__ = "vehicle_classes"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    code: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    active: Mapped[bool]
