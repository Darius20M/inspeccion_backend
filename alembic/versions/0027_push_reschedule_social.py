import sqlalchemy as sa
from alembic import op

revision = "0027_push_reschedule_social"
down_revision = "0026_customer_test_cards"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "push_devices",
        sa.Column("token", sa.String(255), primary_key=True),
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("session_id", sa.Uuid(), sa.ForeignKey("auth_sessions.id", ondelete="CASCADE"), nullable=False),
    )
    op.create_index("ix_push_devices_installation_id", "push_devices", ["installation_id"])
    op.create_index("ix_push_devices_user_id", "push_devices", ["user_id"])
    op.create_table(
        "push_deliveries",
        sa.Column("token", sa.String(255), sa.ForeignKey("push_devices.token", ondelete="CASCADE"), primary_key=True),
        sa.Column("event_key", sa.String(120), primary_key=True),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("target_id", sa.Uuid(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("next_attempt", sa.DateTime(timezone=True)),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("ticket", sa.String(100)),
    )
    op.create_index("ix_push_deliveries_next_attempt", "push_deliveries", ["next_attempt"])
    op.create_table(
        "booking_reschedules",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("booking_id", sa.Uuid(), sa.ForeignKey("bookings.id"), nullable=False),
        sa.Column("customer_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("previous_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("previous_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_booking_reschedules_booking_id", "booking_reschedules", ["booking_id"])
    op.create_table(
        "legal_publications",
        sa.Column("version", sa.String(40), primary_key=True),
        sa.Column("terms_url", sa.String(2048), nullable=False),
        sa.Column("privacy_url", sa.String(2048), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
    )
    op.create_table(
        "legal_consents",
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("version", sa.String(40), sa.ForeignKey("legal_publications.version"), primary_key=True),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "social_identities",
        sa.Column("provider", sa.String(8), primary_key=True),
        sa.Column("subject", sa.String(255), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.UniqueConstraint("user_id", "provider", name="uq_social_identity_user_provider"),
    )
    op.create_index("ix_social_identities_user_id", "social_identities", ["user_id"])
    op.create_table(
        "social_attempts",
        sa.Column("state_hash", sa.String(64), primary_key=True),
        sa.Column("proof_hash", sa.String(64), nullable=False),
        sa.Column("provider", sa.String(8), nullable=False),
        sa.Column("target", sa.String(8), nullable=False),
        sa.Column("nonce", sa.String(100), nullable=False),
        sa.Column("verifier", sa.String(100), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("callback_at", sa.DateTime(timezone=True)),
        sa.Column("subject", sa.String(255)),
        sa.Column("email", sa.String(254)),
        sa.Column("full_name", sa.String(120)),
        sa.Column("failed", sa.Boolean(), nullable=False),
        sa.Column("challenge_hash", sa.String(64), unique=True),
        sa.Column("link_user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE")),
    )
    op.create_index("ix_social_attempts_expires_at", "social_attempts", ["expires_at"])


def downgrade() -> None:
    for table in ("social_attempts", "social_identities", "legal_consents", "legal_publications",
                  "booking_reschedules", "push_deliveries", "push_devices"):
        op.drop_table(table)
