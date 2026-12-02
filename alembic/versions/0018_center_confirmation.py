"""Record automatic expiry of a center confirmation."""

from alembic import op

revision = "0018_center_confirmation"
down_revision = "0017_scheduled_confirmation"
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
    for trigger_table, change in (
        ("bookings", "INSERT OR DELETE"),
        ("inspection_requests", "UPDATE OF status OR DELETE"),
        ("inspections", "INSERT OR UPDATE OF status OR DELETE"),
    ):
        op.execute(f"CREATE OR REPLACE TRIGGER customer_realtime_changed AFTER {change} ON {trigger_table} "
                   "FOR EACH STATEMENT EXECUTE FUNCTION evaluator_realtime_changed()")


def downgrade() -> None:
    for trigger_table in ("bookings", "inspection_requests", "inspections"):
        op.execute(f"DROP TRIGGER customer_realtime_changed ON {trigger_table}")
    table = "inspection_requests"
    constraint = "ck_inspection_request_cancellation"
    op.drop_constraint(constraint, table, type_="check")
    op.execute("ALTER TABLE inspection_requests ADD CONSTRAINT ck_inspection_request_cancellation CHECK ("
               "(status = 'cancelled' AND cancelled_at IS NOT NULL AND cancelled_by IS NOT NULL "
               "AND cancelled_by_kind IS NOT NULL AND cancelled_by_kind IN ('customer', 'company', 'evaluator')) OR "
               "(status <> 'cancelled' AND cancelled_at IS NULL AND cancelled_by IS NULL "
               "AND cancelled_by_kind IS NULL AND cancellation_reason IS NULL)) NOT VALID")
