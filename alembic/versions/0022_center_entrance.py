import sqlalchemy as sa
from alembic import op

revision = "0022_center_entrance"
down_revision = "0021_platform_settings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("centers", sa.Column("entrance_instructions", sa.String(240), nullable=True))
    op.drop_constraint("ck_journey_coordinate_bounds", "booking_journeys", type_="check")
    op.create_check_constraint(
        "ck_journey_coordinate_bounds", "booking_journeys",
        "latitude IS NULL OR (latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180 "
        "AND received_at IS NOT NULL)",
    )


def downgrade() -> None:
    op.drop_constraint("ck_journey_coordinate_bounds", "booking_journeys", type_="check")
    op.execute("UPDATE booking_journeys SET received_at = COALESCE(departed_at, arrived_at, CURRENT_TIMESTAMP) "
               "WHERE received_at IS NULL")
    op.create_check_constraint(
        "ck_journey_coordinate_bounds", "booking_journeys",
        "latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180 AND received_at IS NOT NULL",
    )
    op.drop_column("centers", "entrance_instructions")
