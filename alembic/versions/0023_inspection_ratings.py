import sqlalchemy as sa
from alembic import op

revision = "0023_inspection_ratings"
down_revision = "0022_center_entrance"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "inspection_ratings",
        sa.Column("booking_id", sa.Uuid(), sa.ForeignKey("bookings.id"), primary_key=True),
        sa.Column("evaluator_id", sa.Uuid(), sa.ForeignKey("evaluator_profiles.user_id"), nullable=False),
        sa.Column("stars", sa.SmallInteger(), nullable=False),
        sa.Column("comment", sa.String(500)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("stars BETWEEN 1 AND 5", name="ck_inspection_rating_stars"),
    )
    op.create_index("ix_inspection_ratings_evaluator_id", "inspection_ratings", ["evaluator_id"])


def downgrade() -> None:
    op.drop_table("inspection_ratings")
