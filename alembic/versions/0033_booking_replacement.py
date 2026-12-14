"""Link a cancelled booking to the checkout that searches for its replacement."""

import sqlalchemy as sa
from alembic import op

revision = "0033_booking_replacement"
down_revision = "0032_inspection_smart_checks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("booking_journeys", sa.Column("replacement_checkout_id", sa.Uuid()))
    op.create_foreign_key("fk_journey_replacement_checkout", "booking_journeys", "checkouts",
                          ["replacement_checkout_id"], ["id"], ondelete="SET NULL")
    op.create_index("ix_booking_journeys_replacement_checkout_id", "booking_journeys", ["replacement_checkout_id"])


def downgrade() -> None:
    op.drop_index("ix_booking_journeys_replacement_checkout_id", table_name="booking_journeys")
    op.drop_constraint("fk_journey_replacement_checkout", "booking_journeys", type_="foreignkey")
    op.drop_column("booking_journeys", "replacement_checkout_id")
