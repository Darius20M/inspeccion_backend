"""Cards for Apple Wallet and Google Wallet."""

import sqlalchemy as sa
from alembic import op

revision = "0063_wallet_passes"
down_revision = "0062_team_and_rewards"
branch_labels = None
depends_on = None

AT = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "wallet_passes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("owner_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("inspection_id", sa.Uuid(), sa.ForeignKey("inspections.id")),
        sa.Column("vin", sa.String(17)),
        sa.Column("provider_id", sa.Uuid(), sa.ForeignKey("providers.id", ondelete="CASCADE")),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("created_at", AT, nullable=False),
        sa.Column("revoked_at", AT),
        sa.Column("content_hash", sa.String(64)),
        sa.Column("updated_at", AT, nullable=False),
        sa.Column("checked_at", AT),
        sa.Column("delivered_at", AT),
        sa.Column("deliver_after", AT),
        sa.Column("google_saved_at", AT),
        sa.CheckConstraint("(kind = 'vehicle' AND inspection_id IS NOT NULL AND provider_id IS NULL) OR "
                           "(kind = 'provider' AND provider_id IS NOT NULL AND inspection_id IS NULL AND vin IS NULL)",
                           name="ck_wallet_pass_subject"),
    )
    op.create_index("uq_wallet_pass_vin", "wallet_passes", ["owner_id", "vin"], unique=True,
                    postgresql_where=sa.text("revoked_at IS NULL AND vin IS NOT NULL"))
    op.create_index("uq_wallet_pass_inspection", "wallet_passes", ["owner_id", "inspection_id"], unique=True,
                    postgresql_where=sa.text("revoked_at IS NULL AND vin IS NULL AND inspection_id IS NOT NULL"))
    op.create_index("uq_wallet_pass_provider", "wallet_passes", ["provider_id"], unique=True,
                    postgresql_where=sa.text("revoked_at IS NULL AND provider_id IS NOT NULL"))
    op.create_index("ix_wallet_pass_checked", "wallet_passes", ["checked_at"])
    op.create_table(
        "wallet_devices",
        sa.Column("device_id", sa.String(100), primary_key=True),
        sa.Column("pass_id", sa.Uuid(), sa.ForeignKey("wallet_passes.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("push_token", sa.String(200), nullable=False),
        sa.Column("created_at", AT, nullable=False),
    )
    op.create_index("ix_wallet_device_pass", "wallet_devices", ["pass_id"])


def downgrade() -> None:
    op.drop_table("wallet_devices")
    op.drop_table("wallet_passes")
