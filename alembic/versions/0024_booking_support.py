import sqlalchemy as sa
from alembic import op

revision = "0024_booking_support"
down_revision = "0023_inspection_ratings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "booking_support_cases",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("booking_id", sa.Uuid(), sa.ForeignKey("bookings.id"), nullable=False),
        sa.Column("category", sa.String(12), nullable=False),
        sa.Column("description", sa.String(1500), nullable=False),
        sa.Column("response", sa.String(1500)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("category IN ('report', 'payment', 'service', 'other')", name="ck_booking_support_category"),
        sa.CheckConstraint("(response IS NULL) = (resolved_at IS NULL)", name="ck_booking_support_resolution"),
    )
    op.create_index("ix_booking_support_booking_created", "booking_support_cases", ["booking_id", "created_at", "id"])
    op.create_index("ix_booking_support_created", "booking_support_cases", ["created_at", "id"])


def downgrade() -> None:
    op.drop_table("booking_support_cases")
