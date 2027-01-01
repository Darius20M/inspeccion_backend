from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class LegalPublication(Base):
    __tablename__ = "legal_publications"

    version: Mapped[str] = mapped_column(String(40), primary_key=True)
    terms_url: Mapped[str] = mapped_column(String(2048))
    privacy_url: Mapped[str] = mapped_column(String(2048))
    # The documents as titled sections, to read them inside the app.
    terms_sections: Mapped[list | None] = mapped_column(JSONB(none_as_null=True))
    privacy_sections: Mapped[list | None] = mapped_column(JSONB(none_as_null=True))
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    published_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))


class LegalConsent(Base):
    __tablename__ = "legal_consents"

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    version: Mapped[str] = mapped_column(ForeignKey("legal_publications.version"), primary_key=True)
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
