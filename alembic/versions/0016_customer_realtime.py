"""Scope socket tickets to the evaluator or customer connection."""

import sqlalchemy as sa
from alembic import op

revision = "0016_customer_realtime"
down_revision = "0015_scheduled_requests"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("evaluator_socket_tickets", sa.Column(
        "scope", sa.String(10), server_default="evaluator", nullable=False,
    ))
    op.create_check_constraint("ck_socket_ticket_scope", "evaluator_socket_tickets",
                               "scope IN ('evaluator', 'customer')")


def downgrade() -> None:
    op.drop_constraint("ck_socket_ticket_scope", "evaluator_socket_tickets", type_="check")
    op.drop_column("evaluator_socket_tickets", "scope")
