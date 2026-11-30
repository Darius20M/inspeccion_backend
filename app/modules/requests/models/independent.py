from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class IndependentRequest(Base):
    __tablename__ = "independent_requests"

    request_id: Mapped[UUID] = mapped_column(ForeignKey("inspection_requests.id"), primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    market_id: Mapped[UUID] = mapped_column(ForeignKey("markets.id"))
    service_type_id: Mapped[UUID] = mapped_column(ForeignKey("service_types.id"))
    vehicle_class_id: Mapped[UUID] = mapped_column(ForeignKey("vehicle_classes.id"))
    modality: Mapped[str] = mapped_column(String(8))
    latitude: Mapped[float | None]
    longitude: Mapped[float | None]
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    closes_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    dispatch_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    candidate_offset: Mapped[int] = mapped_column(default=0)
    key_hash: Mapped[str] = mapped_column(String(64))
    input_hash: Mapped[str] = mapped_column(String(64))

    __table_args__ = (
        UniqueConstraint("customer_id", "key_hash", name="uq_independent_customer_key"),
        CheckConstraint("closes_at <= starts_at", name="ck_independent_deadline"),
        CheckConstraint("candidate_offset >= 0", name="ck_independent_candidate_offset"),
        CheckConstraint(
            "(modality = 'home' AND latitude IS NOT NULL AND longitude IS NOT NULL "
            "AND latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180) OR "
            "(modality = 'center' AND latitude IS NULL AND longitude IS NULL)",
            name="ck_independent_destination",
        ),
    )
