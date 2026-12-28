"""Shared visit tracking, the customer's preparation list and the richer device cards."""

import sqlalchemy as sa
from alembic import op

revision = "0053_visit_share_and_prep"
down_revision = "0052_push_journey_card"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "booking_journey_shares",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("booking_id", sa.Uuid(), sa.ForeignKey("bookings.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("audience", sa.String(8), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("view_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_viewed_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("audience IN ('seller', 'family')", name="ck_journey_share_audience"),
        sa.CheckConstraint("view_count >= 0", name="ck_journey_share_views"),
    )
    op.create_index("uq_journey_share_active", "booking_journey_shares", ["booking_id", "audience"], unique=True,
                    postgresql_where=sa.text("revoked_at IS NULL"))
    op.create_table(
        "booking_preparations",
        sa.Column("booking_id", sa.Uuid(), sa.ForeignKey("bookings.id", ondelete="CASCADE"), primary_key=True),
        *(sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.false())
          for name in ("keys", "registration", "space", "receiver")),
        sa.Column("ready_at", sa.DateTime(timezone=True)),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.add_column("push_devices", sa.Column("card_version", sa.SmallInteger(), nullable=False, server_default="0"))
    op.add_column("push_devices", sa.Column("journey_result", sa.Boolean(), nullable=False, server_default=sa.false()))
    # A card can also belong to a checkout that is still searching or to an offer.
    op.drop_constraint("journey_activities_booking_id_fkey", "journey_activities", type_="foreignkey")
    op.alter_column("journey_activities", "booking_id", new_column_name="target_id")


def downgrade() -> None:
    op.execute("DELETE FROM push_deliveries WHERE kind IN ('visit_reminder', 'customer_ready', 'offer_closed')")
    op.execute("DELETE FROM journey_activities WHERE target_id NOT IN (SELECT id FROM bookings)")
    op.alter_column("journey_activities", "target_id", new_column_name="booking_id")
    op.create_foreign_key("journey_activities_booking_id_fkey", "journey_activities", "bookings", ["booking_id"], ["id"],
                          ondelete="CASCADE")
    op.drop_column("push_devices", "journey_result")
    op.drop_column("push_devices", "card_version")
    op.drop_table("booking_preparations")
    op.drop_table("booking_journey_shares")
