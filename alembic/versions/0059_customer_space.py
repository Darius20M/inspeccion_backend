"""The customer's own space: notices, favorites, general questions, invoices and readable legal texts."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0059_customer_space"
down_revision = "0058_platform_staff"
branch_labels = None
depends_on = None

MOMENT = sa.DateTime(timezone=True)
KIND = "(kind = 'business') = (tax_id IS NOT NULL) AND kind IN ('business', 'person')"


def user(**options) -> sa.Column:
    return sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, **options)


def tax_details() -> list[sa.Column]:
    return [sa.Column("kind", sa.String(8), nullable=False), sa.Column("tax_id", sa.String(11)),
            sa.Column("legal_name", sa.String(120), nullable=False), sa.Column("email", sa.String(320), nullable=False)]


def upgrade() -> None:
    op.create_table(
        "customer_alert_settings", user(primary_key=True),
        sa.Column("muted", JSONB(), nullable=False, server_default="[]"),
        sa.Column("email_reports", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_table(
        "customer_favorites", sa.Column("id", sa.Uuid(), primary_key=True), user(),
        sa.Column("provider_id", sa.Uuid(), sa.ForeignKey("providers.id", ondelete="CASCADE")),
        sa.Column("workshop_id", sa.Uuid(), sa.ForeignKey("workshops.id", ondelete="CASCADE")),
        sa.Column("created_at", MOMENT, nullable=False),
        sa.CheckConstraint("(provider_id IS NULL) <> (workshop_id IS NULL)", name="ck_customer_favorite_target"),
        sa.UniqueConstraint("user_id", "provider_id", name="uq_customer_favorite_provider"),
        sa.UniqueConstraint("user_id", "workshop_id", name="uq_customer_favorite_workshop"),
    )
    op.create_table(
        "help_cases", sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("customer_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("category", sa.String(12), nullable=False), sa.Column("description", sa.String(1500), nullable=False),
        sa.Column("response", sa.String(1500)), sa.Column("created_at", MOMENT, nullable=False), sa.Column("resolved_at", MOMENT),
        sa.CheckConstraint("category IN ('report', 'payment', 'service', 'other')", name="ck_help_case_category"),
        sa.CheckConstraint("(response IS NULL) = (resolved_at IS NULL)", name="ck_help_case_resolution"),
    )
    op.create_index("ix_help_cases_customer", "help_cases", ["customer_id", "created_at"])
    op.create_table(
        "help_case_photos", sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("case_id", sa.Uuid(), sa.ForeignKey("help_cases.id", ondelete="CASCADE"), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False), sa.Column("created_at", MOMENT, nullable=False),
    )
    op.create_index("ix_help_case_photos_case_id", "help_case_photos", ["case_id"])
    op.create_table(
        "customer_tax_profiles", user(primary_key=True), *tax_details(), sa.Column("updated_at", MOMENT, nullable=False),
        sa.CheckConstraint(KIND, name="ck_customer_tax_profile_kind"),
    )
    op.create_table(
        "invoices", sa.Column("checkout_id", sa.Uuid(), sa.ForeignKey("checkouts.id"), primary_key=True),
        sa.Column("customer_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False), *tax_details(),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False), sa.Column("tax_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False), sa.Column("requested_at", MOMENT, nullable=False),
        sa.Column("number", sa.String(13), unique=True), sa.Column("issued_at", MOMENT), sa.Column("pdf", sa.LargeBinary()),
        sa.CheckConstraint(KIND, name="ck_invoice_kind"),
        sa.CheckConstraint("amount_minor > 0 AND tax_minor BETWEEN 0 AND amount_minor", name="ck_invoice_amount"),
        sa.CheckConstraint("(number IS NULL) = (issued_at IS NULL) AND (number IS NULL) = (pdf IS NULL)", name="ck_invoice_issue"),
    )
    op.create_index("ix_invoices_customer_id", "invoices", ["customer_id"])
    op.create_index("ix_invoices_requested", "invoices", ["requested_at"])
    op.add_column("workshop_quotes", sa.Column("customer_read_at", MOMENT))
    op.add_column("legal_publications", sa.Column("terms_sections", JSONB()))
    op.add_column("legal_publications", sa.Column("privacy_sections", JSONB()))


def downgrade() -> None:
    op.drop_column("legal_publications", "privacy_sections")
    op.drop_column("legal_publications", "terms_sections")
    op.drop_column("workshop_quotes", "customer_read_at")
    for table in ("invoices", "customer_tax_profiles", "help_case_photos", "help_cases", "customer_favorites", "customer_alert_settings"):
        op.drop_table(table)
