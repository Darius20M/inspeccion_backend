"""Record location verification separately from manually reported arrival."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from alembic import op

revision = "0043_cancellation_policy"
down_revision = "0042_card_payment_management"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("booking_journeys", sa.Column("travel_verified_at", sa.DateTime(timezone=True)))
    op.add_column("booking_journeys", sa.Column("travel_start_distance_m", sa.Integer()))
    op.add_column("booking_journeys", sa.Column("arrival_verified_at", sa.DateTime(timezone=True)))
    op.add_column("inspection_requests", sa.Column("cancellation_review", JSONB()))
    op.add_column("checkout_payments", sa.Column("cancellation_details", JSONB()))


def downgrade() -> None:
    op.drop_column("checkout_payments", "cancellation_details")
    op.drop_column("inspection_requests", "cancellation_review")
    op.drop_column("booking_journeys", "arrival_verified_at")
    op.drop_column("booking_journeys", "travel_start_distance_m")
    op.drop_column("booking_journeys", "travel_verified_at")
