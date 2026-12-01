"""Attach an R2 catalog photo to each vehicle model that has an image."""

import sqlalchemy as sa
from alembic import op

revision = "0013_vehicle_model_photos"
down_revision = "0012_booking_journeys_catalog"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("vehicle_models", sa.Column("photo_key", sa.String(110), nullable=True))


def downgrade() -> None:
    op.drop_column("vehicle_models", "photo_key")
