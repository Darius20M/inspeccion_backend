"""Team permissions and pay, coupons for invited friends, tips and vehicle prices."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0062_team_and_rewards"
down_revision = "0061_workshop_chat"
branch_labels = None
depends_on = None

AT = sa.DateTime(timezone=True)


def reference(name: str, target: str, *, delete: str | None = None, **options) -> sa.Column:
    return sa.Column(name, sa.Uuid(), sa.ForeignKey(target, ondelete=delete), **options)


COUPON = """ AND (
               EXISTS (SELECT 1 FROM checkouts WHERE checkouts.id = OLD.id)
               OR OLD.price - 'coupon_minor' - 'total_minor' - 'platform_net_minor' IS DISTINCT FROM NEW.price - 'coupon_minor' - 'total_minor' - 'platform_net_minor'
               OR (OLD.price->>'total_minor')::bigint + coalesce((OLD.price->>'coupon_minor')::bigint, 0)
                  <> (NEW.price->>'total_minor')::bigint + coalesce((NEW.price->>'coupon_minor')::bigint, 0))"""


def quote_rule(price_exception: str) -> str:
    """What a quote may still change. Its price only moves by a coupon, and only until there is a request."""
    return f"""
        CREATE OR REPLACE FUNCTION allow_checkout_quote_policy_updates() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
          old_core jsonb;
          new_core jsonb;
        BEGIN
          IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'Checkout history is immutable' USING ERRCODE = 'check_violation';
          END IF;
          -- expires_at may change for scheduled payment windows, and starts_at when the customer reschedules.
          IF NEW.id IS DISTINCT FROM OLD.id
             OR NEW.customer_id IS DISTINCT FROM OLD.customer_id
             OR NEW.policy_id IS DISTINCT FROM OLD.policy_id
             OR NEW.channel IS DISTINCT FROM OLD.channel
             OR NEW.timing IS DISTINCT FROM OLD.timing
             OR (NEW.price IS DISTINCT FROM OLD.price{price_exception})
             OR (NEW.starts_at IS DISTINCT FROM OLD.starts_at AND OLD.timing <> 'scheduled')
             OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
            RAISE EXCEPTION 'Checkout history is immutable' USING ERRCODE = 'check_violation';
          END IF;
          old_core := OLD.details - 'cancellation_acceptance' - 'cancellation_waiver' - 'meeting_address';
          new_core := NEW.details - 'cancellation_acceptance' - 'cancellation_waiver' - 'meeting_address';
          IF old_core IS DISTINCT FROM new_core THEN
            RAISE EXCEPTION 'Checkout history is immutable' USING ERRCODE = 'check_violation';
          END IF;
          RETURN NEW;
        END;
        $$
    """


def upgrade() -> None:
    op.execute(quote_rule(COUPON))
    op.add_column("company_memberships", sa.Column("permissions", JSONB(none_as_null=True)))
    op.add_column("companies", sa.Column("home_only", sa.Boolean(), nullable=False, server_default=sa.false()))

    op.create_table(
        "company_team_pay_terms",
        sa.Column("id", sa.Uuid(), primary_key=True),
        reference("company_id", "companies.id", delete="CASCADE", nullable=False),
        reference("evaluator_id", "users.id", delete="CASCADE", nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("percent", sa.Integer()),
        sa.Column("amount_minor", sa.BigInteger()),
        sa.Column("cancellations", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", AT, nullable=False),
        reference("created_by", "users.id", delete="SET NULL"),
        sa.CheckConstraint("(kind = 'percent' AND percent BETWEEN 1 AND 100 AND amount_minor IS NULL) OR "
                           "(kind IN ('visit', 'salary') AND amount_minor > 0 AND percent IS NULL)", name="ck_company_team_pay_terms"),
    )
    op.create_index("ix_company_team_pay_terms", "company_team_pay_terms", ["company_id", "evaluator_id", "created_at"])
    op.create_table(
        "company_team_payments",
        sa.Column("id", sa.Uuid(), primary_key=True),
        reference("company_id", "companies.id", delete="CASCADE", nullable=False),
        reference("evaluator_id", "users.id", delete="CASCADE", nullable=False),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("method", sa.String(8), nullable=False),
        sa.Column("paid_at", AT, nullable=False),
        reference("paid_by", "users.id", delete="SET NULL"),
        sa.CheckConstraint("amount_minor > 0 AND method IN ('transfer', 'cash', 'check') AND extract(day FROM month) = 1",
                           name="ck_company_team_payment"),
    )
    op.create_index("ix_company_team_payments", "company_team_payments", ["company_id", "month", "evaluator_id"])

    op.create_table(
        "referral_codes",
        reference("user_id", "users.id", delete="CASCADE", primary_key=True),
        sa.Column("code", sa.String(12), nullable=False, unique=True),
    )
    op.create_table(
        "referrals",
        reference("friend_id", "users.id", delete="CASCADE", primary_key=True),
        reference("inviter_id", "users.id", delete="CASCADE", nullable=False),
        sa.Column("created_at", AT, nullable=False),
        sa.Column("completed_at", AT),
        sa.CheckConstraint("friend_id <> inviter_id", name="ck_referral_people"),
    )
    op.create_index("ix_referrals_inviter_id", "referrals", ["inviter_id"])
    op.create_table(
        "customer_coupons",
        sa.Column("id", sa.Uuid(), primary_key=True),
        reference("user_id", "users.id", delete="CASCADE", nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        reference("friend_id", "users.id", delete="SET NULL"),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("minimum_minor", sa.BigInteger(), nullable=False),
        sa.Column("created_at", AT, nullable=False),
        sa.Column("expires_at", AT, nullable=False),
        reference("quote_id", "checkout_quotes.id", delete="SET NULL", unique=True),
        sa.CheckConstraint("kind IN ('welcome', 'friend') AND amount_minor > 0 AND minimum_minor > amount_minor", name="ck_customer_coupon"),
    )
    op.create_index("ix_customer_coupons_user_id", "customer_coupons", ["user_id"])
    op.create_table(
        "inspection_tips",
        reference("booking_id", "bookings.id", primary_key=True),
        reference("checkout_id", "checkout_payments.checkout_id", nullable=False, unique=True),
        reference("evaluator_id", "evaluator_profiles.user_id", nullable=False),
        reference("company_id", "companies.id"),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("method_brand", sa.String(16)),
        sa.Column("method_last4", sa.String(4)),
        sa.Column("created_at", AT, nullable=False),
        sa.Column("refunded_at", AT),
        sa.CheckConstraint("amount_minor > 0", name="ck_inspection_tip_amount"),
    )
    op.create_index("ix_inspection_tips_evaluator_id", "inspection_tips", ["evaluator_id"])
    op.create_index("ix_inspection_tips_company_id", "inspection_tips", ["company_id"])
    op.create_table(
        "vehicle_listings",
        sa.Column("id", sa.Uuid(), primary_key=True),
        reference("vehicle_model_id", "vehicle_models.id", delete="CASCADE", nullable=False),
        sa.Column("year", sa.SmallInteger(), nullable=False),
        sa.Column("price_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        reference("booking_id", "bookings.id", delete="CASCADE", unique=True),
        sa.Column("observed_at", AT, nullable=False),
        sa.CheckConstraint("price_minor > 0 AND year BETWEEN 1950 AND 2100", name="ck_vehicle_listing"),
    )
    op.create_index("ix_vehicle_listings_model", "vehicle_listings", ["vehicle_model_id", "year", "observed_at"])


def downgrade() -> None:
    op.execute(quote_rule(""))
    for table in ("vehicle_listings", "inspection_tips", "customer_coupons", "referrals", "referral_codes",
                  "company_team_payments", "company_team_pay_terms"):
        op.drop_table(table)
    op.drop_column("companies", "home_only")
    op.drop_column("company_memberships", "permissions")
