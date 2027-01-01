from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class CompanyMembership(Base):
    __tablename__ = "company_memberships"

    company_id: Mapped[UUID] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    role: Mapped[str] = mapped_column(String(12))
    active: Mapped[bool] = mapped_column(default=True)
    # Null keeps what the role always had. See memberships/permissions.py.
    permissions: Mapped[list[str] | None] = mapped_column(JSONB(none_as_null=True))

    __table_args__ = (
        CheckConstraint("role IN ('OWNER', 'ADMIN', 'EVALUATOR')", name="ck_company_membership_role"),
    )


class CompanyInvitation(Base):
    __tablename__ = "company_invitations"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    email: Mapped[str] = mapped_column(String(254))
    role: Mapped[str] = mapped_column(String(12))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closure: Mapped[str | None] = mapped_column(String(12))

    __table_args__ = (
        CheckConstraint("role IN ('ADMIN', 'EVALUATOR')", name="ck_company_invitation_role"),
        CheckConstraint(
            "closure IS NULL OR (closed_at IS NOT NULL AND closure IN ('accepted', 'revoked', 'superseded'))",
            name="ck_company_invitation_closure",
        ),
    )
