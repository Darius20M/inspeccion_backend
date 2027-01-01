"""Partner workshops and what a customer asks them to repair from a delivered report."""
from datetime import date, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    SmallInteger,
    String,
    UniqueConstraint,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Workshop(Base):
    __tablename__ = "workshops"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String(60))
    # Only the platform sees the tax number: it is part of the review before publishing.
    tax_id: Mapped[str] = mapped_column(String(20), unique=True)
    phone: Mapped[str] = mapped_column(String(20))
    sector: Mapped[str] = mapped_column(String(80))
    address: Mapped[str] = mapped_column(String(160))
    city: Mapped[str] = mapped_column(String(80))
    latitude: Mapped[float]
    longitude: Mapped[float]
    timezone: Mapped[str] = mapped_column(String(64))
    currency: Mapped[str] = mapped_column(String(3))
    hours: Mapped[list] = mapped_column(JSONB)
    closed_on: Mapped[list] = mapped_column(JSONB)
    # Checklist keys it repairs, e.g. "brakes", and the other services it offers.
    repairs: Mapped[list] = mapped_column(JSONB)
    services: Mapped[list] = mapped_column(JSONB)
    warranty_months: Mapped[int] = mapped_column(SmallInteger)
    active: Mapped[bool] = mapped_column(server_default=true())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180", name="ck_workshop_location"),
        CheckConstraint("warranty_months BETWEEN 0 AND 60", name="ck_workshop_warranty"),
    )


class WorkshopImage(Base):
    __tablename__ = "workshop_images"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workshop_id: Mapped[UUID] = mapped_column(ForeignKey("workshops.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(8))
    data: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("kind IN ('logo', 'cover', 'photo')", name="ck_workshop_image_kind"),
        Index("ix_workshop_images_workshop", "workshop_id", "kind", "created_at"),
    )


class WorkshopWatch(Base):
    """Someone who wants to know when a workshop joins near this point."""
    __tablename__ = "workshop_watches"

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    booking_id: Mapped[UUID] = mapped_column(ForeignKey("bookings.id", ondelete="CASCADE"))
    latitude: Mapped[float]
    longitude: Mapped[float]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class WorkshopRequest(Base):
    __tablename__ = "workshop_requests"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    inspection_id: Mapped[UUID] = mapped_column(ForeignKey("inspections.id"), index=True)
    customer_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    status: Mapped[str] = mapped_column(String(10))
    timing: Mapped[str] = mapped_column(String(8))
    note: Mapped[str | None] = mapped_column(String(300))
    # What the workshop was shown, kept as it was even if the plan changes later.
    findings: Mapped[list] = mapped_column(JSONB)
    vehicle: Mapped[str | None] = mapped_column(String(200))
    latitude: Mapped[float]
    longitude: Mapped[float]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    quote_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("workshop_quotes.id", use_alter=True, name="fk_workshop_request_quote"))
    booked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    visit_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    repairing_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stars: Mapped[int | None] = mapped_column(SmallInteger)
    comment: Mapped[str | None] = mapped_column(String(500))

    __table_args__ = (
        CheckConstraint("status IN ('open', 'booked', 'done', 'cancelled')", name="ck_workshop_request_status"),
        CheckConstraint("timing IN ('asap', 'month', 'compare')", name="ck_workshop_request_timing"),
        CheckConstraint("status NOT IN ('booked', 'done') OR (quote_id IS NOT NULL AND booked_at IS NOT NULL "
                        "AND visit_at IS NOT NULL)", name="ck_workshop_request_visit"),
        CheckConstraint("(status = 'done') = (finished_at IS NOT NULL) AND (status = 'done') = (stars IS NOT NULL) "
                        "AND (stars IS NULL OR stars BETWEEN 1 AND 5)", name="ck_workshop_request_rating"),
    )


class WorkshopQuote(Base):
    """One workshop's answer. Without an answer yet, it is the invitation to quote."""
    __tablename__ = "workshop_quotes"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    request_id: Mapped[UUID] = mapped_column(ForeignKey("workshop_requests.id", ondelete="CASCADE"))
    workshop_id: Mapped[UUID] = mapped_column(ForeignKey("workshops.id"), index=True)
    status: Mapped[str] = mapped_column(String(8))
    seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lines: Mapped[list | None] = mapped_column(JSONB(none_as_null=True))
    total_minor: Mapped[int | None] = mapped_column(BigInteger)
    original_parts: Mapped[bool | None]
    work_days: Mapped[int | None] = mapped_column(SmallInteger)
    pickup: Mapped[bool | None]
    warranty_months: Mapped[int | None] = mapped_column(SmallInteger)
    message: Mapped[str | None] = mapped_column(String(500))
    valid_until: Mapped[date | None] = mapped_column(Date)
    customer_read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Whoever attends the workshop from the panel.
    workshop_read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("request_id", "workshop_id", name="uq_workshop_quote_request"),
        CheckConstraint("status IN ('sent', 'seen', 'quoted', 'declined')", name="ck_workshop_quote_status"),
        CheckConstraint("status <> 'quoted' OR (answered_at IS NOT NULL AND lines IS NOT NULL AND total_minor > 0 "
                        "AND original_parts IS NOT NULL AND work_days >= 0 AND pickup IS NOT NULL "
                        "AND warranty_months >= 0 AND valid_until IS NOT NULL)", name="ck_workshop_quote_answer"),
        Index("ix_workshop_quotes_waiting", "request_id", postgresql_where=text("status IN ('sent', 'seen')")),
    )


class WorkshopMessage(Base):
    __tablename__ = "workshop_messages"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    quote_id: Mapped[UUID] = mapped_column(ForeignKey("workshop_quotes.id", ondelete="CASCADE"))
    from_customer: Mapped[bool]
    body: Mapped[str] = mapped_column(String(1000))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_workshop_messages_quote", "quote_id", "created_at"),)


class WorkshopMessagePhoto(Base):
    __tablename__ = "workshop_message_photos"

    message_id: Mapped[UUID] = mapped_column(ForeignKey("workshop_messages.id", ondelete="CASCADE"), primary_key=True)
    data: Mapped[bytes] = mapped_column(LargeBinary)
