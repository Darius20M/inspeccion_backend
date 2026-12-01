"""Persist customer-owned vehicles for inspection requests.

This revision restores the migration recorded by the configured database. Its
DDL was reconstructed from the live table definition because the original
revision file is absent from the repository and its remote main branch.
"""

from alembic import op
import sqlalchemy as sa

revision = "0010_customer_vehicles"
down_revision = "0009_evaluator_realtime"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "customer_vehicles",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("vehicle_class_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("plate", sa.String(16), nullable=True),
        sa.CheckConstraint("year >= 1886", name="ck_customer_vehicle_year"),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["vehicle_class_id"], ["vehicle_classes.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_customer_vehicles_owner_id", "customer_vehicles", ["owner_id"])


def downgrade() -> None:
    op.drop_index("ix_customer_vehicles_owner_id", table_name="customer_vehicles")
    op.drop_table("customer_vehicles")
