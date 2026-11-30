from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class HomeCoverage(Base):
    __tablename__ = "provider_home_coverage"

    provider_id: Mapped[UUID] = mapped_column(ForeignKey("providers.id", ondelete="CASCADE"), primary_key=True)
    latitude: Mapped[float]
    longitude: Mapped[float]
    max_drive_meters: Mapped[int]

    __table_args__ = (
        CheckConstraint("latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180",
                        name="ck_home_coverage_coordinates"),
        CheckConstraint("max_drive_meters BETWEEN 100 AND 200000", name="ck_home_coverage_distance"),
    )
