from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

PROPOSAL_CAPACITY = 5


class Proposal(Base):
    __tablename__ = "proposals"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    request_id: Mapped[UUID] = mapped_column(ForeignKey("independent_requests.request_id"))
    invitation_id: Mapped[UUID] = mapped_column(ForeignKey("dispatch_invitations.id"), unique=True)
    provider_id: Mapped[UUID] = mapped_column(ForeignKey("providers.id"))
    quote_id: Mapped[UUID] = mapped_column(ForeignKey("quotes.id"), unique=True)
    provider_name: Mapped[str] = mapped_column(String(120))
    slot: Mapped[int]
    status: Mapped[str] = mapped_column(String(12))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("request_id", "provider_id", name="uq_proposal_request_provider"),
        CheckConstraint(f"slot BETWEEN 1 AND {PROPOSAL_CAPACITY}", name="ck_proposal_slot"),
        CheckConstraint("status IN ('active', 'accepted', 'discarded', 'expired', 'unavailable', 'closed')",
                        name="ck_proposal_status"),
        CheckConstraint("created_at < expires_at", name="ck_proposal_deadline"),
        Index("uq_proposal_active_slot", "request_id", "slot", unique=True,
              postgresql_where=text("status = 'active'")),
    )
