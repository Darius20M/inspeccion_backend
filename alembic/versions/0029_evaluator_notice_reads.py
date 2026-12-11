import sqlalchemy as sa
from alembic import op

revision = "0029_evaluator_notice_reads"
down_revision = "0028_booking_message_read"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "evaluator_notification_receipts",
        sa.Column("evaluator_id", sa.Uuid(), sa.ForeignKey("evaluator_profiles.user_id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("notice_key", sa.String(64), primary_key=True),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("evaluator_notification_receipts")
