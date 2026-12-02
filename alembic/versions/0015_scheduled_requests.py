"""Persist scheduled publications and editable evaluator profiles."""

import sqlalchemy as sa
from alembic import op

revision = "0015_scheduled_requests"
down_revision = "0014_customer_acceptance_chat"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("inspection_requests", sa.Column(
        "scheduled_publication", sa.Boolean(), nullable=False, server_default=sa.false(),
    ))
    op.create_table(
        "scheduled_requests",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("customer_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("market_id", sa.Uuid(), sa.ForeignKey("markets.id"), nullable=False),
        sa.Column("service_type_id", sa.Uuid(), sa.ForeignKey("service_types.id"), nullable=False),
        sa.Column("vehicle_class_id", sa.Uuid(), sa.ForeignKey("vehicle_classes.id"), nullable=False),
        sa.Column("vehicle_description", sa.String(100), nullable=False),
        sa.Column("latitude", sa.Float(), nullable=False),
        sa.Column("longitude", sa.Float(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("booking_id", sa.Uuid(), sa.ForeignKey("bookings.id"), unique=True),
        sa.Column("evaluator_id", sa.Uuid(), sa.ForeignKey("users.id")),
        sa.Column("cancelled_by", sa.String(9)),
    )
    for name in ("customer_id", "evaluator_id", "starts_at"):
        op.create_index(f"ix_scheduled_requests_{name}", "scheduled_requests", [name])
    op.add_column("evaluator_profiles", sa.Column("personal_details", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("evaluator_profiles", "personal_details")
    op.drop_table("scheduled_requests")
    op.drop_column("inspection_requests", "scheduled_publication")
