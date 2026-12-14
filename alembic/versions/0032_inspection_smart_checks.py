"""Save physical observations for the suggested vehicle checks."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0032_inspection_smart_checks"
down_revision = "0031_vehicle_intelligence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("inspections", sa.Column("smart_checks", JSONB))


def downgrade() -> None:
    op.drop_column("inspections", "smart_checks")
