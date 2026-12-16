"""Restore the public provider details revision applied in development."""

import sqlalchemy as sa
from alembic import op

revision = "0041_public_provider_details"
down_revision = "0040_dlocal_saved_cards"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("centers", sa.Column("public_entrance_instructions", sa.String(240)))
    op.add_column("inspection_ratings", sa.Column("publish_comment", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("inspection_ratings", "publish_comment")
    op.drop_column("centers", "public_entrance_instructions")
