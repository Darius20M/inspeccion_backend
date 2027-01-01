from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class WalletPass(Base):
    """A card for Apple Wallet or Google Wallet: a customer's vehicle, or the public profile of a provider."""
    __tablename__ = "wallet_passes"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    kind: Mapped[str] = mapped_column(String(8))
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # The report the card started from. With a VIN, the card follows the newest report of that vehicle.
    inspection_id: Mapped[UUID | None] = mapped_column(ForeignKey("inspections.id"))
    vin: Mapped[str | None] = mapped_column(String(17))
    provider_id: Mapped[UUID | None] = mapped_column(ForeignKey("providers.id", ondelete="CASCADE"))
    # SHA-256 of the token in the QR. The token itself is derived from the server secret, never stored.
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # What the phones should be showing, and since when.
    content_hash: Mapped[str | None] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deliver_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    google_saved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("(kind = 'vehicle' AND inspection_id IS NOT NULL AND provider_id IS NULL) OR "
                        "(kind = 'provider' AND provider_id IS NOT NULL AND inspection_id IS NULL AND vin IS NULL)",
                        name="ck_wallet_pass_subject"),
        Index("uq_wallet_pass_vin", "owner_id", "vin", unique=True,
              postgresql_where=text("revoked_at IS NULL AND vin IS NOT NULL")),
        Index("uq_wallet_pass_inspection", "owner_id", "inspection_id", unique=True,
              postgresql_where=text("revoked_at IS NULL AND vin IS NULL AND inspection_id IS NOT NULL")),
        Index("uq_wallet_pass_provider", "provider_id", unique=True,
              postgresql_where=text("revoked_at IS NULL AND provider_id IS NOT NULL")),
        Index("ix_wallet_pass_checked", "checked_at"),
    )


class WalletDevice(Base):
    """An iPhone that holds the card and wants its updates."""
    __tablename__ = "wallet_devices"

    device_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    pass_id: Mapped[UUID] = mapped_column(ForeignKey("wallet_passes.id", ondelete="CASCADE"), primary_key=True)
    push_token: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_wallet_device_pass", "pass_id"),)
