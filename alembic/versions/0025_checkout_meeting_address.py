import sqlalchemy as sa
from alembic import op

revision = "0025_checkout_meeting_address"
down_revision = "0024_booking_support"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("checkouts", sa.Column("meeting_address", sa.String(240)))


def downgrade() -> None:
    op.drop_column("checkouts", "meeting_address")
