from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

MAX_BASE_MINOR = 100_000_000
MAX_TRAVEL_PER_KM_MINOR = 1_000_000


class ProviderRate(Base):
    __tablename__ = "provider_rates"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    provider_id: Mapped[UUID] = mapped_column(ForeignKey("providers.id"), index=True)
    service_type_id: Mapped[UUID] = mapped_column(ForeignKey("service_types.id"))
    vehicle_class_id: Mapped[UUID] = mapped_column(ForeignKey("vehicle_classes.id"))
    modality: Mapped[str] = mapped_column(String(8))
    current_version: Mapped[int]

    __table_args__ = (
        UniqueConstraint("provider_id", "service_type_id", "vehicle_class_id", "modality",
                         name="uq_provider_rate_dimensions"),
        CheckConstraint("modality IN ('home', 'center')", name="ck_provider_rate_modality"),
    )


class RateVersion(Base):
    __tablename__ = "provider_rate_versions"

    rate_id: Mapped[UUID] = mapped_column(ForeignKey("provider_rates.id"), primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    base_minor: Mapped[int] = mapped_column(BigInteger)
    duration_minutes: Mapped[int]
    active: Mapped[bool]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(f"base_minor BETWEEN 1 AND {MAX_BASE_MINOR}", name="ck_rate_amount"),
        CheckConstraint("duration_minutes BETWEEN 5 AND 480", name="ck_rate_duration"),
    )


class Quote(Base):
    __tablename__ = "quotes"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    customer_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    rate_id: Mapped[UUID]
    rate_version: Mapped[int]
    market_id: Mapped[UUID]
    policy_version: Mapped[int]
    center_id: Mapped[UUID | None] = mapped_column(ForeignKey("centers.id"))
    center_snapshot: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    destination_latitude: Mapped[float | None]
    destination_longitude: Mapped[float | None]
    base_minor: Mapped[int] = mapped_column(BigInteger)
    travel_minor: Mapped[int] = mapped_column(BigInteger)
    service_minor: Mapped[int] = mapped_column(BigInteger, server_default="0")
    extras_minor: Mapped[int] = mapped_column(BigInteger, server_default="0")
    tax_minor: Mapped[int] = mapped_column(BigInteger)
    total_minor: Mapped[int] = mapped_column(BigInteger)
    distance_meters: Mapped[int]
    currency: Mapped[str] = mapped_column(String(3))
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)

    __table_args__ = (
        ForeignKeyConstraint(["rate_id", "rate_version"], ["provider_rate_versions.rate_id",
                                                          "provider_rate_versions.version"]),
        ForeignKeyConstraint(["market_id", "policy_version"], ["travel_policies.market_id",
                                                             "travel_policies.version"]),
        CheckConstraint("total_minor = base_minor + travel_minor + service_minor + extras_minor + tax_minor AND "
                        "base_minor > 0 AND travel_minor >= 0 AND service_minor >= 0 AND extras_minor >= 0 AND tax_minor >= 0 AND distance_meters >= 0",
                        name="ck_quote_amounts"),
        CheckConstraint("(center_id IS NOT NULL AND center_snapshot IS NOT NULL "
                        "AND destination_latitude IS NULL AND destination_longitude IS NULL) OR "
                        "(center_id IS NULL AND center_snapshot IS NULL "
                        "AND destination_latitude IS NOT NULL AND destination_longitude IS NOT NULL)",
                        name="ck_quote_destination"),
    )
