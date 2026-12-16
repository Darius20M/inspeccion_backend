"""Record the supported display tier for saved cards."""

import sqlalchemy as sa
from alembic import op

revision = "0045_card_tier"
down_revision = "0044_card_issuer"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("dlocal_saved_cards", sa.Column("card_tier", sa.String(length=12), nullable=True))


def downgrade() -> None:
    op.drop_column("dlocal_saved_cards", "card_tier")
