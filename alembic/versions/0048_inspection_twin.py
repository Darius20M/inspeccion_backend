"""Freeze vehicle representation and time live updates."""
import sqlalchemy as sa
from alembic import op

revision = "0048_inspection_twin"
down_revision = "0047_evaluator_verification"
branch_labels = depends_on = None


def upgrade():
    op.add_column("inspections", sa.Column("twin_model", sa.String(48)))
    op.add_column("inspections", sa.Column("progress_at", sa.DateTime(timezone=True)))
    op.add_column("inspections", sa.Column("live_field", sa.String(40)))
    op.execute("""
        UPDATE inspections SET twin_model = lower(trim(vehicle_class_name)) || '-v1'
        WHERE status='draft' AND twin_model IS NULL
          AND lower(trim(vehicle_class_name)) IN ('suv','sedan','pickup','hatchback','minivan')
    """)


def downgrade():
    for column in ("live_field", "progress_at", "twin_model"):
        op.drop_column("inspections", column)
