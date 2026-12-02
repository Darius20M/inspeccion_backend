"""Scope WebSocket tickets and wake subscriptions for booking changes."""

import sqlalchemy as sa
from alembic import op

revision = "0016_customer_realtime"
down_revision = "0015_scheduled_requests"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("evaluator_socket_tickets", sa.Column(
        "scope", sa.String(10), nullable=False, server_default="evaluator",
    ))
    op.create_check_constraint(
        "ck_socket_ticket_scope", "evaluator_socket_tickets", "scope IN ('evaluator', 'customer')",
    )
    for table, change in (
        ("bookings", "INSERT OR DELETE"),
        ("inspection_requests", "UPDATE OF status OR DELETE"),
        ("inspections", "INSERT OR UPDATE OF status OR DELETE"),
    ):
        op.execute(f"CREATE TRIGGER customer_realtime_changed AFTER {change} ON {table} "
                   "FOR EACH STATEMENT EXECUTE FUNCTION evaluator_realtime_changed()")


def downgrade() -> None:
    for table in ("bookings", "inspection_requests", "inspections"):
        op.execute(f"DROP TRIGGER customer_realtime_changed ON {table}")
    op.drop_constraint("ck_socket_ticket_scope", "evaluator_socket_tickets", type_="check")
    op.drop_column("evaluator_socket_tickets", "scope")
