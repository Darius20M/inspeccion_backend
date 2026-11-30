from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class DispatchInvitation(Base):
    __tablename__ = "dispatch_invitations"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    request_id: Mapped[UUID] = mapped_column(ForeignKey("independent_requests.request_id"))
    evaluator_id: Mapped[UUID] = mapped_column(ForeignKey("evaluator_profiles.user_id"), index=True)
    provider_id: Mapped[UUID] = mapped_column(ForeignKey("providers.id"))
    center_id: Mapped[UUID | None] = mapped_column(ForeignKey("centers.id"))
    preview_quote_id: Mapped[UUID | None] = mapped_column(ForeignKey("quotes.id"), unique=True)
    status: Mapped[str] = mapped_column(String(12))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("request_id", "evaluator_id", name="uq_dispatch_request_evaluator"),
        UniqueConstraint("request_id", "provider_id", name="uq_dispatch_request_provider"),
        CheckConstraint("status IN ('pending', 'declined', 'submitted', 'expired', 'closed')",
                        name="ck_dispatch_invitation_status"),
    )
