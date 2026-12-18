"""Apply the public-comment check to databases that already ran 0041."""

from alembic import op

revision = "0050_public_rating_check"
down_revision = "0049_checkout_system_author"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Deployments may have run different copies of 0041. Preserve all existing
    # directions and opt-ins, defaulting to private when the column is absent.
    op.execute("ALTER TABLE centers ADD COLUMN IF NOT EXISTS public_entrance_instructions VARCHAR(240)")
    op.execute("ALTER TABLE inspection_ratings ADD COLUMN IF NOT EXISTS publish_comment BOOLEAN NOT NULL DEFAULT FALSE")
    op.execute("""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conrelid = 'inspection_ratings'::regclass
                  AND conname = 'ck_inspection_rating_public_comment'
            ) THEN
                ALTER TABLE inspection_ratings
                ADD CONSTRAINT ck_inspection_rating_public_comment
                CHECK (NOT publish_comment OR comment IS NOT NULL);
            END IF;
        END $$;
    """)


def downgrade() -> None:
    op.drop_constraint("ck_inspection_rating_public_comment", "inspection_ratings", type_="check")
