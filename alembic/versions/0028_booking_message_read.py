import sqlalchemy as sa
from alembic import op

revision = "0028_booking_message_read"
down_revision = "0027_push_reschedule_social"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("booking_messages", sa.Column("read_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("booking_messages", "read_at")
