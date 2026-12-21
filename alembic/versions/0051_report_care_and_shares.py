"""Customer care plan for report findings and revocable, verifiable report links."""

import sqlalchemy as sa
from alembic import op

revision = "0051_report_care_and_shares"
down_revision = "0050_public_rating_check"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "inspection_care_plans",
        sa.Column("inspection_id", sa.Uuid(), sa.ForeignKey("inspections.id"), primary_key=True),
        sa.Column("reminders", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "inspection_finding_progress",
        sa.Column("inspection_id", sa.Uuid(), sa.ForeignKey("inspections.id"), primary_key=True),
        sa.Column("field_key", sa.String(40), primary_key=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.Column("reminded_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("resolved_at IS NOT NULL OR reminded_at IS NOT NULL", name="ck_finding_progress_state"),
    )
    op.create_table(
        "inspection_report_shares",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("inspection_id", sa.Uuid(), sa.ForeignKey("inspections.id"), nullable=False),
        sa.Column("report_id", sa.Uuid(), sa.ForeignKey("inspection_reports.id"), nullable=False),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("audience", sa.String(8), nullable=False),
        sa.Column("include_photos", sa.Boolean(), nullable=False),
        sa.Column("show_vin", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("view_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_viewed_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("audience IN ('buyer', 'bank', 'insurer')", name="ck_report_share_audience"),
        sa.CheckConstraint("expires_at > created_at AND view_count >= 0", name="ck_report_share_window"),
    )
    op.create_index("ix_report_share_inspection", "inspection_report_shares", ["inspection_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_report_share_inspection", table_name="inspection_report_shares")
    op.drop_table("inspection_report_shares")
    op.drop_table("inspection_finding_progress")
    op.drop_table("inspection_care_plans")
