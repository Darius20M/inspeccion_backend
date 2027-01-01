from datetime import date, datetime
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, CheckConstraint, Date, DateTime, ForeignKey, Index, String, true
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class TeamPayTerms(Base):
    """How a company pays one of its evaluators. A change adds a row, so what was already done keeps its terms."""
    __tablename__ = "company_team_pay_terms"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"))
    evaluator_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(8))
    percent: Mapped[int | None]
    amount_minor: Mapped[int | None] = mapped_column(BigInteger)
    cancellations: Mapped[bool] = mapped_column(default=True, server_default=true())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    __table_args__ = (
        CheckConstraint("(kind = 'percent' AND percent BETWEEN 1 AND 100 AND amount_minor IS NULL) OR "
                        "(kind IN ('visit', 'salary') AND amount_minor > 0 AND percent IS NULL)", name="ck_company_team_pay_terms"),
        Index("ix_company_team_pay_terms", "company_id", "evaluator_id", "created_at"),
    )


class TeamPayment(Base):
    """The company writes down what it already paid. The money moves outside Chequeao."""
    __tablename__ = "company_team_payments"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    company_id: Mapped[UUID] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"))
    evaluator_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    month: Mapped[date] = mapped_column(Date)
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    method: Mapped[str] = mapped_column(String(8))
    paid_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    paid_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    __table_args__ = (
        CheckConstraint("amount_minor > 0 AND method IN ('transfer', 'cash', 'check') AND extract(day FROM month) = 1",
                        name="ck_company_team_payment"),
        Index("ix_company_team_payments", "company_id", "month", "evaluator_id"),
    )
