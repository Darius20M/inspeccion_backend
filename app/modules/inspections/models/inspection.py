from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

MAX_EVIDENCE = 20


class InspectionTemplate(Base):
    __tablename__ = "inspection_templates"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    service_type_id: Mapped[UUID] = mapped_column(ForeignKey("service_types.id"))
    version: Mapped[int]
    title: Mapped[str] = mapped_column(String(120))
    fields: Mapped[list[dict]] = mapped_column(JSONB)
    required_photos: Mapped[int]
    current: Mapped[bool]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("service_type_id", "version", name="uq_inspection_template_version"),
        CheckConstraint("version > 0", name="ck_inspection_template_version"),
        CheckConstraint(f"required_photos BETWEEN 0 AND {MAX_EVIDENCE}", name="ck_inspection_template_photos"),
        Index("uq_inspection_template_current", "service_type_id", unique=True, postgresql_where=text("current")),
    )


class Inspection(Base):
    __tablename__ = "inspections"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    booking_id: Mapped[UUID] = mapped_column(ForeignKey("bookings.id"), unique=True)
    template_id: Mapped[UUID] = mapped_column(ForeignKey("inspection_templates.id"))
    service_name: Mapped[str] = mapped_column(String(120))
    vehicle_class_name: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(12))
    revision: Mapped[int]
    twin_model: Mapped[str | None] = mapped_column(String(48))
    progress_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    live_field: Mapped[str | None] = mapped_column(String(40))
    answers: Mapped[dict] = mapped_column(JSONB)
    notes: Mapped[str | None] = mapped_column(String(2000))
    vin: Mapped[str | None] = mapped_column(String(17))
    vehicle_intelligence: Mapped[dict | None] = mapped_column(JSONB)
    customer_vehicle_details: Mapped[dict | None] = mapped_column(JSONB)
    smart_checks: Mapped[dict | None] = mapped_column(JSONB)
    odometer_km: Mapped[int | None]
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("revision > 0", name="ck_inspection_revision"),
        CheckConstraint("vin ~ '^[A-HJ-NPR-Z0-9]{17}$'", name="ck_inspection_vin"),
        CheckConstraint("odometer_km BETWEEN 0 AND 100000000", name="ck_inspection_odometer"),
        CheckConstraint("(status = 'draft' AND submitted_at IS NULL) OR "
                        "(status = 'submitted' AND submitted_at IS NOT NULL)", name="ck_inspection_status"),
    )
