"""Keep scheduled evaluator proposals separate from confirmed bookings."""

import sqlalchemy as sa
from alembic import op

revision = "0017_scheduled_confirmation"
down_revision = "0016_provider_any_request"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("scheduled_requests", sa.Column("proposed_quote_id", sa.Uuid(), nullable=True))
    op.add_column("scheduled_requests", sa.Column("proposal_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("fk_scheduled_proposed_quote", "scheduled_requests", "quotes", ["proposed_quote_id"], ["id"])
    op.create_unique_constraint("uq_scheduled_proposed_quote", "scheduled_requests", ["proposed_quote_id"])


def downgrade() -> None:
    op.drop_constraint("uq_scheduled_proposed_quote", "scheduled_requests", type_="unique")
    op.drop_constraint("fk_scheduled_proposed_quote", "scheduled_requests", type_="foreignkey")
    op.drop_column("scheduled_requests", "proposal_id")
    op.drop_column("scheduled_requests", "proposed_quote_id")
