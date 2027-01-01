"""Company public profile, withdrawals, chat, days off, review replies and notices."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0055_company_workspace"
down_revision = "0054_reschedule_quote_start"
branch_labels = None
depends_on = None

moment = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.add_column("companies", sa.Column("description", sa.String(300)))
    op.create_table(
        "company_images",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("company_id", sa.Uuid(), sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", moment, nullable=False),
        sa.CheckConstraint("kind IN ('logo', 'cover', 'photo')", name="ck_company_image_kind"),
    )
    op.create_index("ix_company_images_company", "company_images", ["company_id", "kind", "created_at"])
    op.create_table(
        "company_payout_accounts",
        sa.Column("company_id", sa.Uuid(), sa.ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("id", sa.Uuid(), nullable=False, unique=True),
        sa.Column("bank", sa.String(80), nullable=False),
        sa.Column("holder", sa.String(120), nullable=False),
        sa.Column("account_type", sa.String(8), nullable=False),
        sa.Column("last4", sa.String(4), nullable=False),
        sa.Column("updated_at", moment, nullable=False),
        sa.CheckConstraint("account_type IN ('savings', 'checking') AND last4 ~ '^[0-9]{4}$'", name="ck_company_payout_account"),
    )
    op.create_table(
        "company_alert_settings",
        sa.Column("company_id", sa.Uuid(), sa.ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("muted", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("daily_email", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("read_at", moment),
        sa.Column("last_email_on", sa.Date()),
    )
    op.create_table(
        "company_chat_reads",
        sa.Column("booking_id", sa.Uuid(), sa.ForeignKey("bookings.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("read_at", moment, nullable=False),
    )
    op.create_table(
        "booking_message_photos",
        sa.Column("message_id", sa.Uuid(), sa.ForeignKey("booking_messages.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("data", sa.LargeBinary(), nullable=False),
    )
    op.add_column("booking_support_cases", sa.Column("company_id", sa.Uuid(), sa.ForeignKey("companies.id")))
    op.create_table(
        "booking_support_photos",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("case_id", sa.Uuid(), sa.ForeignKey("booking_support_cases.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", moment, nullable=False),
    )
    op.add_column("inspection_ratings", sa.Column("reply", sa.String(500)))
    op.add_column("inspection_ratings", sa.Column("replied_at", moment))
    op.create_check_constraint("ck_inspection_rating_reply", "inspection_ratings", "(reply IS NULL) = (replied_at IS NULL)")
    # A day off the company gives is an ordinary manual block, so every search already respects it.
    op.add_column("calendar_blocks", sa.Column("company_id", sa.Uuid(), sa.ForeignKey("companies.id")))
    op.add_column("calendar_blocks", sa.Column("note", sa.String(80)))


def downgrade() -> None:
    op.drop_column("calendar_blocks", "note")
    op.drop_column("calendar_blocks", "company_id")
    op.drop_constraint("ck_inspection_rating_reply", "inspection_ratings")
    op.drop_column("inspection_ratings", "replied_at")
    op.drop_column("inspection_ratings", "reply")
    op.drop_table("booking_support_photos")
    # A company case would otherwise show up as the customer's own.
    op.execute("DELETE FROM booking_support_cases WHERE company_id IS NOT NULL")
    op.drop_column("booking_support_cases", "company_id")
    for table in ("booking_message_photos", "company_chat_reads", "company_alert_settings", "company_payout_accounts", "company_images"):
        op.drop_table(table)
    op.drop_column("companies", "description")
