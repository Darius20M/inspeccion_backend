"""Friends who are invited, the coupons they earn, tips and what a vehicle sells for."""
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, SmallInteger, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ReferralCode(Base):
    __tablename__ = "referral_codes"

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    code: Mapped[str] = mapped_column(String(12), unique=True)


class Referral(Base):
    __tablename__ = "referrals"

    friend_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    inviter_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # When the friend got the first report, with or without a coupon for whoever invited.
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (CheckConstraint("friend_id <> inviter_id", name="ck_referral_people"),)


class Coupon(Base):
    __tablename__ = "customer_coupons"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(8))
    friend_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    minimum_minor: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # The quote it was last applied to. It is spent only while that quote is a live or finished request.
    quote_id: Mapped[UUID | None] = mapped_column(ForeignKey("checkout_quotes.id", ondelete="SET NULL"), unique=True)

    __table_args__ = (CheckConstraint("kind IN ('welcome', 'friend') AND amount_minor > 0 AND minimum_minor > amount_minor",
                                      name="ck_customer_coupon"),)


class InspectionTip(Base):
    """Charged apart from the inspection. All of it belongs to the evaluator."""
    __tablename__ = "inspection_tips"

    booking_id: Mapped[UUID] = mapped_column(ForeignKey("bookings.id"), primary_key=True)
    checkout_id: Mapped[UUID] = mapped_column(ForeignKey("checkout_payments.checkout_id"), unique=True)
    evaluator_id: Mapped[UUID] = mapped_column(ForeignKey("evaluator_profiles.user_id"), index=True)
    company_id: Mapped[UUID | None] = mapped_column(ForeignKey("companies.id"), index=True)
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    method_brand: Mapped[str | None] = mapped_column(String(16))
    method_last4: Mapped[str | None] = mapped_column(String(4))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    refunded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (CheckConstraint("amount_minor > 0", name="ck_inspection_tip_amount"),)


class VehicleListing(Base):
    """One price somebody asked for a vehicle: from a list an administrator loads, or from a customer about to buy."""
    __tablename__ = "vehicle_listings"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    vehicle_model_id: Mapped[UUID] = mapped_column(ForeignKey("vehicle_models.id", ondelete="CASCADE"))
    year: Mapped[int] = mapped_column(SmallInteger)
    price_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    booking_id: Mapped[UUID | None] = mapped_column(ForeignKey("bookings.id", ondelete="CASCADE"), unique=True)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("price_minor > 0 AND year BETWEEN 1950 AND 2100", name="ck_vehicle_listing"),
        Index("ix_vehicle_listings_model", "vehicle_model_id", "year", "observed_at"),
    )
