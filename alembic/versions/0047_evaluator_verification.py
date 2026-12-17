"""Store unique account phones and private evaluator verification documents."""

import sqlalchemy as sa
from alembic import op

revision = "0047_evaluator_verification"
down_revision = "0046_quote_acceptance_updates"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("phone", sa.String(16)))
    op.create_unique_constraint("uq_users_phone", "users", ["phone"])
    op.create_check_constraint("ck_users_phone_e164", "users", "phone ~ '^[+][1-9][0-9]{6,14}$'")
    op.execute("""
        WITH legacy AS (
            SELECT user_id, phone FROM customer_profiles
            UNION ALL
            SELECT user_id, personal_details->>'phone' FROM evaluator_profiles
        ), cleaned AS (
            SELECT user_id, regexp_replace(btrim(phone), '[ ().-]', '', 'g') AS phone
            FROM legacy WHERE phone IS NOT NULL
        ), normalized AS (
            SELECT DISTINCT user_id, CASE
                WHEN phone ~ '^[+][1-9][0-9]{6,14}$' THEN phone
                WHEN phone ~ '^00[1-9][0-9]{6,14}$' THEN '+' || substr(phone, 3)
                WHEN phone ~ '^8(09|29|49)[0-9]{7}$' THEN '+1' || phone
                WHEN phone ~ '^18(09|29|49)[0-9]{7}$' THEN '+' || phone
            END AS phone FROM cleaned
        ), valid AS (
            SELECT user_id, phone, count(*) OVER (PARTITION BY user_id) AS numbers,
                count(*) OVER (PARTITION BY phone) AS owners
            FROM normalized WHERE phone IS NOT NULL
        )
        UPDATE users SET phone = valid.phone FROM valid
        WHERE users.id = valid.user_id AND valid.numbers = 1 AND valid.owners = 1
    """)
    op.add_column("evaluator_profiles", sa.Column("verification_required", sa.Boolean(), nullable=False,
                                                  server_default=sa.false()))
    op.add_column("evaluator_profiles", sa.Column("verification_submitted_at", sa.DateTime(timezone=True)))
    op.create_table(
        "evaluator_identity_documents",
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("evaluator_profiles.user_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("kind", sa.String(16), primary_key=True),
        sa.Column("encrypted_image", sa.LargeBinary(), nullable=False),
        sa.CheckConstraint("kind IN ('id_front', 'id_back', 'driver_license', 'selfie')", name="ck_evaluator_document_kind"),
    )


def downgrade() -> None:
    op.drop_table("evaluator_identity_documents")
    op.drop_column("evaluator_profiles", "verification_submitted_at")
    op.drop_column("evaluator_profiles", "verification_required")
    op.drop_constraint("ck_users_phone_e164", "users", type_="check")
    op.drop_constraint("uq_users_phone", "users", type_="unique")
    op.drop_column("users", "phone")
