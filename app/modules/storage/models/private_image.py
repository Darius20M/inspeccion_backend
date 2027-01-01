from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, LargeBinary
from sqlalchemy.orm import Mapped, deferred, mapped_column

from app.db.base import Base


class BookingMessagePhoto(Base):
    __tablename__ = "booking_message_photos"

    message_id: Mapped[UUID] = mapped_column(ForeignKey("booking_messages.id", ondelete="CASCADE"), primary_key=True)
    data: Mapped[bytes] = deferred(mapped_column(LargeBinary))


class SupportCasePhoto(Base):
    __tablename__ = "booking_support_photos"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    case_id: Mapped[UUID] = mapped_column(ForeignKey("booking_support_cases.id", ondelete="CASCADE"), index=True)
    data: Mapped[bytes] = deferred(mapped_column(LargeBinary))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
