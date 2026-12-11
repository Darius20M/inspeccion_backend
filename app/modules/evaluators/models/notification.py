from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class EvaluatorNotificationReceipt(Base):
    __tablename__ = "evaluator_notification_receipts"

    evaluator_id: Mapped[UUID] = mapped_column(ForeignKey("evaluator_profiles.user_id", ondelete="CASCADE"), primary_key=True)
    notice_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
