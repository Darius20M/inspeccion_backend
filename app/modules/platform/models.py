from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, LargeBinary, String
from sqlalchemy.orm import Mapped, deferred, mapped_column

from app.db.base import Base


class Announcement(Base):
    """A notice an administrator sent to many people. The push worker reads its words from here."""
    __tablename__ = "platform_announcements"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(60))
    body: Mapped[str] = mapped_column(String(180))
    audience: Mapped[str] = mapped_column(String(12))
    people: Mapped[int]
    devices: Mapped[int]
    emails: Mapped[int]
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)

    __table_args__ = (
        CheckConstraint("audience IN ('everyone', 'customers', 'evaluators', 'companies')", name="ck_platform_announcement_audience"),
    )


class CompanyDocument(Base):
    """Papers of a company that the administration keeps, encrypted like the identity documents."""
    __tablename__ = "company_documents"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    media_type: Mapped[str] = mapped_column(String(20))
    encrypted_data: Mapped[bytes] = deferred(mapped_column(LargeBinary, nullable=False))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("media_type IN ('image/jpeg', 'application/pdf')", name="ck_company_document_type"),
    )
