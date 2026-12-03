"""Track the customer profile schema already shipped to the shared database."""

import sqlalchemy as sa
from alembic import op

revision = "0019_customer_profile"
down_revision = "0018_center_confirmation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "customer_profiles",
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("phone", sa.String(25)),
        sa.Column("city", sa.String(80)),
        sa.Column("photo", sa.Text()),
    )


def downgrade() -> None:
    op.drop_table("customer_profiles")
