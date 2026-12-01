from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class CustomerVehicle(Base):
    __tablename__ = "customer_vehicles"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    vehicle_class_id: Mapped[UUID] = mapped_column(ForeignKey("vehicle_classes.id"))
    name: Mapped[str] = mapped_column(String(80))
    year: Mapped[int]
    plate: Mapped[str | None] = mapped_column(String(16))

    __table_args__ = (CheckConstraint("year >= 1886", name="ck_customer_vehicle_year"),)


class VehicleModel(Base):
    __tablename__ = "vehicle_models"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    make: Mapped[str] = mapped_column(String(80))
    model: Mapped[str] = mapped_column(String(110))
    category_code: Mapped[str] = mapped_column(ForeignKey("vehicle_classes.code"), index=True)
    priority: Mapped[int]
    search_text: Mapped[str]
    photo_key: Mapped[str | None] = mapped_column(String(110))

    __table_args__ = (
        UniqueConstraint("make", "model", name="uq_vehicle_model_name"),
        Index("ix_vehicle_models_order", "priority", "make", "model", "id"),
    )
