"""Per-device choice of the lock screen tracking card."""

import sqlalchemy as sa
from alembic import op

revision = "0052_push_journey_card"
down_revision = "0051_report_care_and_shares"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name in ("journey_card", "journey_vehicle"):
        op.add_column("push_devices", sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("push_devices", sa.Column("activity_token", sa.String(400)))
    op.add_column("push_devices", sa.Column("activity_language", sa.String(2)))
    op.add_column("push_devices", sa.Column("activity_assets", sa.String(400)))
    op.create_table(
        "journey_activities",
        sa.Column("device", sa.String(255), primary_key=True),
        sa.Column("booking_id", sa.Uuid(), sa.ForeignKey("bookings.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("channel_id", sa.String(64), nullable=False),
        sa.Column("started", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("ended", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("close_after", sa.DateTime(timezone=True), nullable=False, index=True),
    )


def downgrade() -> None:
    op.execute("DELETE FROM push_deliveries WHERE kind = 'journey'")
    op.drop_table("journey_activities")
    for name in ("activity_assets", "activity_language", "activity_token", "journey_vehicle", "journey_card"):
        op.drop_column("push_devices", name)
