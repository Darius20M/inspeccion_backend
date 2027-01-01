from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    String,
    func,
    literal_column,
    text,
)
from sqlalchemy.dialects.postgresql import ExcludeConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

ACTIVE_BLOCKS = ("held", "confirmed", "in_progress")
ACTIVE_BLOCKS_SQL = "status IN ('held', 'confirmed', 'in_progress')"


class CalendarBlock(Base):
    __tablename__ = "calendar_blocks"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    evaluator_id: Mapped[UUID] = mapped_column(ForeignKey("evaluator_profiles.user_id"), index=True)
    center_id: Mapped[UUID | None] = mapped_column(ForeignKey("centers.id"), index=True)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(12))
    source: Mapped[str] = mapped_column(String(8))
    # Only on days off a company gave to its evaluator.
    company_id: Mapped[UUID | None] = mapped_column(ForeignKey("companies.id"))
    note: Mapped[str | None] = mapped_column(String(80))

    __table_args__ = (
        CheckConstraint("starts_at < ends_at", name="ck_calendar_block_interval"),
        CheckConstraint("status IN ('held', 'confirmed', 'in_progress', 'cancelled', 'completed')",
                        name="ck_calendar_block_status"),
        CheckConstraint("(status <> 'held' OR expires_at IS NOT NULL) AND "
                        "(source = 'booking' OR (source = 'manual' AND center_id IS NULL))",
                        name="ck_calendar_block_source"),
        ExcludeConstraint(
            (evaluator_id, "="), (func.tstzrange(starts_at, ends_at, literal_column("'[)'")), "&&"),
            name="ex_calendar_evaluator_overlap", using="gist", where=text(ACTIVE_BLOCKS_SQL),
        ),
    )
