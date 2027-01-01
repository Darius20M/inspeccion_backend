"""Administrator areas, withdrawal review, hidden reviews and announcements."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0058_platform_staff"
down_revision = "0057_workshops"
branch_labels = None
depends_on = None

REVIEW = "ck_evaluator_withdrawal_review"


def upgrade() -> None:
    op.add_column("user_roles", sa.Column("areas", JSONB(none_as_null=True)))
    op.add_column("inspection_ratings", sa.Column("hidden_at", sa.DateTime(timezone=True)))
    op.add_column("evaluator_payout_accounts", sa.Column("encrypted_number", sa.String(255)))
    op.add_column("company_payout_accounts", sa.Column("encrypted_number", sa.String(255)))
    for column in (
        sa.Column("holder", sa.String(120)), sa.Column("account_type", sa.String(8)),
        sa.Column("encrypted_number", sa.String(255)), sa.Column("paid_at", sa.DateTime(timezone=True)),
        sa.Column("reference", sa.String(100)), sa.Column("rejected_at", sa.DateTime(timezone=True)),
        sa.Column("rejection_reason", sa.String(250)),
    ):
        op.add_column("evaluator_withdrawals", column)
    op.create_unique_constraint("uq_evaluator_withdrawal_reference", "evaluator_withdrawals", ["reference"])
    op.create_check_constraint(
        REVIEW, "evaluator_withdrawals",
        "(paid_at IS NULL OR rejected_at IS NULL) AND (paid_at IS NULL) = (reference IS NULL) "
        "AND (rejected_at IS NULL) = (rejection_reason IS NULL)",
    )
    op.create_table(
        "platform_announcements",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("title", sa.String(60), nullable=False),
        sa.Column("body", sa.String(180), nullable=False),
        sa.Column("audience", sa.String(12), nullable=False),
        sa.Column("people", sa.Integer(), nullable=False),
        sa.Column("devices", sa.Integer(), nullable=False),
        sa.Column("emails", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, index=True),
        sa.CheckConstraint("audience IN ('everyone', 'customers', 'evaluators', 'companies')", name="ck_platform_announcement_audience"),
    )
    op.create_table(
        "company_documents",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("company_id", sa.Uuid(), sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("media_type", sa.String(20), nullable=False),
        sa.Column("encrypted_data", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("media_type IN ('image/jpeg', 'application/pdf')", name="ck_company_document_type"),
    )


def downgrade() -> None:
    op.drop_table("company_documents")
    op.drop_table("platform_announcements")
    op.drop_constraint(REVIEW, "evaluator_withdrawals", type_="check")
    op.drop_constraint("uq_evaluator_withdrawal_reference", "evaluator_withdrawals", type_="unique")
    for name in ("rejection_reason", "rejected_at", "reference", "paid_at", "encrypted_number", "account_type", "holder"):
        op.drop_column("evaluator_withdrawals", name)
    op.drop_column("company_payout_accounts", "encrypted_number")
    op.drop_column("evaluator_payout_accounts", "encrypted_number")
    op.drop_column("inspection_ratings", "hidden_at")
    op.drop_column("user_roles", "areas")
