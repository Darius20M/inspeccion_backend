"""Persist unrestricted independent evaluator preferences."""

import sqlalchemy as sa
from alembic import op

revision = "0016_provider_any_request"
down_revision = "0016_customer_realtime"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("providers", sa.Column("accept_any_request", sa.Boolean(), server_default=sa.false(), nullable=False))


def downgrade() -> None:
    op.drop_column("providers", "accept_any_request")
