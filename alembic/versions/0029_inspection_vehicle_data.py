"""Store the observed VIN and odometer on each inspection."""

import sqlalchemy as sa
from alembic import op

revision = "0029_inspection_vehicle_data"
down_revision = "0028_booking_message_read"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("inspections", sa.Column("vin", sa.String(length=17), nullable=True))
    op.add_column("inspections", sa.Column("odometer_km", sa.Integer(), nullable=True))
    op.create_check_constraint("ck_inspection_vin", "inspections", "vin ~ '^[A-HJ-NPR-Z0-9]{17}$'")
    op.create_check_constraint("ck_inspection_odometer", "inspections", "odometer_km BETWEEN 0 AND 100000000")


def downgrade() -> None:
    op.drop_constraint("ck_inspection_odometer", "inspections", type_="check")
    op.drop_constraint("ck_inspection_vin", "inspections", type_="check")
    op.drop_column("inspections", "odometer_km")
    op.drop_column("inspections", "vin")
