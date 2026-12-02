from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, ForeignKey, String, false
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Provider(Base):
    __tablename__ = "providers"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    market_id: Mapped[UUID] = mapped_column(ForeignKey("markets.id"), index=True)
    evaluator_id: Mapped[UUID | None] = mapped_column(ForeignKey("evaluator_profiles.user_id"), unique=True)
    company_id: Mapped[UUID | None] = mapped_column(ForeignKey("companies.id"), unique=True)
    display_name: Mapped[str] = mapped_column(String(120))
    active: Mapped[bool]
    accept_any_request: Mapped[bool] = mapped_column(server_default=false())

    __table_args__ = (
        CheckConstraint("(evaluator_id IS NULL) <> (company_id IS NULL)", name="ck_provider_identity"),
    )
