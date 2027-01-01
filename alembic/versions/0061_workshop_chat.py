"""Read receipts and private pictures in the conversation with a workshop."""

import sqlalchemy as sa
from alembic import op

revision = "0061_workshop_chat"
down_revision = "0060_audit_reasons"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("workshop_quotes", sa.Column("workshop_read_at", sa.DateTime(timezone=True)))
    # Whatever came before an answer was read.
    op.execute("""UPDATE workshop_quotes SET workshop_read_at = answered.at FROM (
        SELECT quote_id, max(created_at) AS at FROM workshop_messages WHERE NOT from_customer GROUP BY quote_id
    ) AS answered WHERE answered.quote_id = workshop_quotes.id""")
    op.create_table(
        "workshop_message_photos",
        sa.Column("message_id", sa.Uuid(), sa.ForeignKey("workshop_messages.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("data", sa.LargeBinary(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("workshop_message_photos")
    op.drop_column("workshop_quotes", "workshop_read_at")
