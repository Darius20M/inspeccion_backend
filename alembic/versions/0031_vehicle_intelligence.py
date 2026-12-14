"""Cache decoded VINs and preserve vehicle data with the inspection."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0031_vehicle_intelligence"
down_revision = "0030_merge_inspection_notices"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "vehicle_vin_lookups",
        sa.Column("vin", sa.String(17), primary_key=True),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("intelligence", JSONB),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.add_column("inspections", sa.Column("vehicle_intelligence", JSONB))
    op.add_column("inspections", sa.Column("customer_vehicle_details", JSONB))


def downgrade() -> None:
    op.drop_column("inspections", "customer_vehicle_details")
    op.drop_column("inspections", "vehicle_intelligence")
    op.drop_table("vehicle_vin_lookups")
