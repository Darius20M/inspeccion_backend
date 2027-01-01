"""Why an administrator suspended someone or hid a review."""

import sqlalchemy as sa
from alembic import op

revision = "0060_audit_reasons"
down_revision = "0059_customer_space"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("auth_audit_events", sa.Column("reason", sa.String(250)))


def downgrade() -> None:
    op.drop_column("auth_audit_events", "reason")
