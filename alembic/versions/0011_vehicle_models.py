"""Add the searchable vehicle make and model catalog.

The original revision file was absent from this checkout. Its table definition
was restored from the live database catalog metadata.
"""

from alembic import op
import sqlalchemy as sa

revision = "0011_vehicle_models"
down_revision = "0010_customer_vehicles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "vehicle_models",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("make", sa.String(80), nullable=False),
        sa.Column("model", sa.String(110), nullable=False),
        sa.Column("category_code", sa.String(40), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("search_text", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["category_code"], ["vehicle_classes.code"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("make", "model", name="uq_vehicle_model_name"),
    )
    op.create_index("ix_vehicle_models_category_code", "vehicle_models", ["category_code"])
    op.create_index("ix_vehicle_models_order", "vehicle_models", ["priority", "make", "model", "id"])


def downgrade() -> None:
    op.drop_index("ix_vehicle_models_order", table_name="vehicle_models")
    op.drop_index("ix_vehicle_models_category_code", table_name="vehicle_models")
    op.drop_table("vehicle_models")
