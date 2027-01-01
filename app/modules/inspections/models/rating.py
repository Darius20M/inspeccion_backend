from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, SmallInteger, String, false
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class InspectionRating(Base):
    __tablename__ = "inspection_ratings"

    booking_id: Mapped[UUID] = mapped_column(ForeignKey("bookings.id"), primary_key=True)
    evaluator_id: Mapped[UUID] = mapped_column(ForeignKey("evaluator_profiles.user_id"), index=True)
    stars: Mapped[int] = mapped_column(SmallInteger)
    comment: Mapped[str | None] = mapped_column(String(500))
    publish_comment: Mapped[bool] = mapped_column(server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    reply: Mapped[str | None] = mapped_column(String(500))
    replied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # An administrator took the comment off public pages. The stars still count.
    hidden_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("(reply IS NULL) = (replied_at IS NULL)", name="ck_inspection_rating_reply"),
        CheckConstraint("stars BETWEEN 1 AND 5", name="ck_inspection_rating_stars"),
        CheckConstraint("NOT publish_comment OR comment IS NOT NULL", name="ck_inspection_rating_public_comment"),
    )
