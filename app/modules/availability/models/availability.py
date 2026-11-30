from uuid import UUID, uuid4

from sqlalchemy import ForeignKey, Index, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Availability(Base):
    __tablename__ = "evaluator_availability"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    evaluator_id: Mapped[UUID] = mapped_column(ForeignKey("evaluator_profiles.user_id"), index=True)
    company_id: Mapped[UUID | None] = mapped_column(ForeignKey("companies.id"))
    hours: Mapped[list[dict]] = mapped_column(JSONB)

    __table_args__ = (
        UniqueConstraint("evaluator_id", "company_id", name="uq_availability_evaluator_company"),
        Index("uq_availability_independent", "evaluator_id", unique=True,
              postgresql_where=text("company_id IS NULL")),
    )
