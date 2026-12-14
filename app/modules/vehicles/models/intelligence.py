from datetime import datetime

from sqlalchemy import DateTime, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class VinLookupCache(Base):
    __tablename__ = "vehicle_vin_lookups"

    vin: Mapped[str] = mapped_column(String(17), primary_key=True)
    status: Mapped[str] = mapped_column(String(12))
    intelligence: Mapped[dict | None] = mapped_column(JSONB)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
