"""Allow deployment configuration to publish policies without a user account."""

from alembic import op
import sqlalchemy as sa

revision = "0049_checkout_system_author"
down_revision = "0048_inspection_twin"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("checkout_policies", "created_by", existing_type=sa.Uuid(), nullable=True)


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM checkout_policies WHERE created_by IS NULL)")):
        raise RuntimeError("The previous schema cannot represent checkout policies published by the system.")
    op.alter_column("checkout_policies", "created_by", existing_type=sa.Uuid(), nullable=False)
