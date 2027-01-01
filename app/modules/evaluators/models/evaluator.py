from datetime import datetime
from uuid import UUID

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, LargeBinary, String, false, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class EvaluatorProfile(Base):
    __tablename__ = "evaluator_profiles"

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    capabilities: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    status: Mapped[str] = mapped_column(String(12), default="pending")
    personal_details: Mapped[dict | None] = mapped_column(JSON)
    verification_required: Mapped[bool] = mapped_column(server_default=false())
    verification_submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verification_corrections: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))

    __table_args__ = (
        CheckConstraint("status IN ('pending', 'approved', 'rejected', 'suspended')", name="ck_evaluator_status"),
    )


class EvaluatorIdentityDocument(Base):
    __tablename__ = "evaluator_identity_documents"

    user_id: Mapped[UUID] = mapped_column(ForeignKey("evaluator_profiles.user_id", ondelete="CASCADE"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    encrypted_image: Mapped[bytes] = mapped_column(LargeBinary)

    __table_args__ = (
        CheckConstraint("kind IN ('id_front', 'id_back', 'driver_license', 'selfie')", name="ck_evaluator_document_kind"),
    )
