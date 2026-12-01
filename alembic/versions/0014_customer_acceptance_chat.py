"""Add customer consent for live evaluator assignments and booking chat."""

from alembic import op
import sqlalchemy as sa

revision = "0014_customer_acceptance_chat"
down_revision = "0013_vehicle_model_photos"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_checkout_status", "checkouts", type_="check")
    op.create_check_constraint(
        "ck_checkout_status",
        "checkouts",
        "status IN ('searching', 'awaiting_assignment', 'awaiting_customer', 'assigned', 'cancelled', 'unfulfilled')",
    )
    op.create_table(
        "booking_messages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("booking_id", sa.Uuid(), nullable=False),
        sa.Column("sender_id", sa.Uuid(), nullable=False),
        sa.Column("body", sa.String(2000), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["booking_id"], ["bookings.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["sender_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("length(trim(body)) BETWEEN 1 AND 2000", name="ck_booking_message_body"),
    )
    op.create_index("ix_booking_messages_booking_created", "booking_messages", ["booking_id", "created_at", "id"])
    op.drop_table("evaluator_test_requests")


def downgrade() -> None:
    op.drop_index("ix_booking_messages_booking_created", table_name="booking_messages")
    op.drop_table("booking_messages")
    op.drop_constraint("ck_checkout_status", "checkouts", type_="check")
    op.create_check_constraint(
        "ck_checkout_status",
        "checkouts",
        "status IN ('searching', 'awaiting_assignment', 'assigned', 'cancelled', 'unfulfilled')",
    )
    op.create_table(
        "evaluator_test_requests",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("evaluator_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("customer_name", sa.String(60), nullable=False),
        sa.Column("vehicle", sa.String(100), nullable=False),
        sa.Column("latitude", sa.Float(), nullable=False),
        sa.Column("longitude", sa.Float(), nullable=False),
        sa.Column("amount_minor", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True)),
        sa.Column("declined", sa.Boolean(), nullable=False),
        sa.CheckConstraint("latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180 AND amount_minor >= 0",
                           name="ck_evaluator_test_request"),
    )
    op.create_index("ix_evaluator_test_inbox", "evaluator_test_requests", ["evaluator_id", "expires_at"])
    op.execute("""CREATE TRIGGER evaluator_realtime_changed AFTER INSERT OR UPDATE OR DELETE ON evaluator_test_requests
      FOR EACH STATEMENT EXECUTE FUNCTION evaluator_realtime_changed()""")
