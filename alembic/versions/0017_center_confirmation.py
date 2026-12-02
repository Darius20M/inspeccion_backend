"""Record automatic expiry of a center confirmation."""

from alembic import op

revision = "0017_center_confirmation"
down_revision = "0016_customer_realtime"
branch_labels = None
depends_on = None


def upgrade() -> None:
    table = "inspection_requests"
    constraint = "ck_inspection_request_cancellation"
    op.drop_constraint(constraint, table, type_="check")
    op.create_check_constraint(constraint, table,
        "(status = 'cancelled' AND cancelled_at IS NOT NULL AND cancelled_by_kind IS NOT NULL AND "
        "((cancelled_by IS NOT NULL AND cancelled_by_kind IN ('customer', 'company', 'evaluator')) OR "
        "(cancelled_by IS NULL AND cancelled_by_kind = 'system'))) OR "
        "(status <> 'cancelled' AND cancelled_at IS NULL AND cancelled_by IS NULL "
        "AND cancelled_by_kind IS NULL AND cancellation_reason IS NULL)")


def downgrade() -> None:
    table = "inspection_requests"
    constraint = "ck_inspection_request_cancellation"
    op.drop_constraint(constraint, table, type_="check")
    op.execute("ALTER TABLE inspection_requests ADD CONSTRAINT ck_inspection_request_cancellation CHECK ("
               "(status = 'cancelled' AND cancelled_at IS NOT NULL AND cancelled_by IS NOT NULL "
               "AND cancelled_by_kind IS NOT NULL AND cancelled_by_kind IN ('customer', 'company', 'evaluator')) OR "
               "(status <> 'cancelled' AND cancelled_at IS NULL AND cancelled_by IS NULL "
               "AND cancelled_by_kind IS NULL AND cancellation_reason IS NULL)) NOT VALID")
