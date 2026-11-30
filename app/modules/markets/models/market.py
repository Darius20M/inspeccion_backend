from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Market(Base):
    __tablename__ = "markets"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    country_code: Mapped[str] = mapped_column(String(2))
    code: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(120))
    currency: Mapped[str] = mapped_column(String(3))
    timezone: Mapped[str] = mapped_column(String(64))
    active: Mapped[bool]
    estimate_min_samples: Mapped[int]
    policy_version: Mapped[int]

    __table_args__ = (
        UniqueConstraint("country_code", "code", name="uq_market_country_code"),
        CheckConstraint("estimate_min_samples BETWEEN 2 AND 12", name="ck_market_sample_count"),
    )


class TravelPolicy(Base):
    __tablename__ = "travel_policies"

    market_id: Mapped[UUID] = mapped_column(ForeignKey("markets.id"), primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    included_meters: Mapped[int]
    per_km_minor: Mapped[int]
    tax_bps: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("included_meters >= 0 AND per_km_minor >= 0", name="ck_travel_policy_amounts"),
        CheckConstraint("tax_bps BETWEEN 0 AND 10000", name="ck_travel_policy_tax"),
    )
