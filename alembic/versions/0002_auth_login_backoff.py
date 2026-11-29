"""Store progressive login delays with the persistent rate budgets."""

from alembic import op
import sqlalchemy as sa

revision = "0002_auth_login_backoff"
down_revision = "0001_auth_identity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("auth_rate_limits", sa.Column("blocked_until", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("auth_rate_limits", "blocked_until")
