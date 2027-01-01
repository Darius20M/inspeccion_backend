"""Remember which identity photos an administrator asked to repeat."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0056_verification_corrections"
down_revision = "0055_company_workspace"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("evaluator_profiles", sa.Column("verification_corrections", JSONB(none_as_null=True)))


def downgrade() -> None:
    op.drop_column("evaluator_profiles", "verification_corrections")
