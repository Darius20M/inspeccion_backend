"""Partner workshops: directory, quotes for a report's findings and repair visits."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0057_workshops"
down_revision = "0056_verification_corrections"
branch_labels = None
depends_on = None


def upgrade() -> None:
    moment = sa.DateTime(timezone=True)
    op.create_table(
        "workshops",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("kind", sa.String(60), nullable=False),
        sa.Column("tax_id", sa.String(20), nullable=False, unique=True),
        sa.Column("phone", sa.String(20), nullable=False),
        sa.Column("sector", sa.String(80), nullable=False),
        sa.Column("address", sa.String(160), nullable=False),
        sa.Column("city", sa.String(80), nullable=False),
        sa.Column("latitude", sa.Float(), nullable=False),
        sa.Column("longitude", sa.Float(), nullable=False),
        sa.Column("timezone", sa.String(64), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("hours", JSONB(), nullable=False),
        sa.Column("closed_on", JSONB(), nullable=False),
        sa.Column("repairs", JSONB(), nullable=False),
        sa.Column("services", JSONB(), nullable=False),
        sa.Column("warranty_months", sa.SmallInteger(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", moment, nullable=False),
        sa.CheckConstraint("latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180", name="ck_workshop_location"),
        sa.CheckConstraint("warranty_months BETWEEN 0 AND 60", name="ck_workshop_warranty"),
    )
    op.create_table(
        "workshop_images",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("workshop_id", sa.Uuid(), sa.ForeignKey("workshops.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", moment, nullable=False),
        sa.CheckConstraint("kind IN ('logo', 'cover', 'photo')", name="ck_workshop_image_kind"),
    )
    op.create_index("ix_workshop_images_workshop", "workshop_images", ["workshop_id", "kind", "created_at"])
    op.create_table(
        "workshop_watches",
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("booking_id", sa.Uuid(), sa.ForeignKey("bookings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("latitude", sa.Float(), nullable=False),
        sa.Column("longitude", sa.Float(), nullable=False),
        sa.Column("created_at", moment, nullable=False),
    )
    op.create_table(
        "workshop_requests",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("inspection_id", sa.Uuid(), sa.ForeignKey("inspections.id"), nullable=False),
        sa.Column("customer_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("timing", sa.String(8), nullable=False),
        sa.Column("note", sa.String(300)),
        sa.Column("findings", JSONB(), nullable=False),
        sa.Column("vehicle", sa.String(200)),
        sa.Column("latitude", sa.Float(), nullable=False),
        sa.Column("longitude", sa.Float(), nullable=False),
        sa.Column("created_at", moment, nullable=False),
        sa.Column("quote_id", sa.Uuid()),
        sa.Column("booked_at", moment),
        sa.Column("visit_at", moment),
        sa.Column("repairing_at", moment),
        sa.Column("ready_at", moment),
        sa.Column("finished_at", moment),
        sa.Column("stars", sa.SmallInteger()),
        sa.Column("comment", sa.String(500)),
        sa.CheckConstraint("status IN ('open', 'booked', 'done', 'cancelled')", name="ck_workshop_request_status"),
        sa.CheckConstraint("timing IN ('asap', 'month', 'compare')", name="ck_workshop_request_timing"),
        sa.CheckConstraint("status NOT IN ('booked', 'done') OR (quote_id IS NOT NULL AND booked_at IS NOT NULL "
                           "AND visit_at IS NOT NULL)", name="ck_workshop_request_visit"),
        sa.CheckConstraint("(status = 'done') = (finished_at IS NOT NULL) AND (status = 'done') = (stars IS NOT NULL) "
                           "AND (stars IS NULL OR stars BETWEEN 1 AND 5)", name="ck_workshop_request_rating"),
    )
    op.create_index("ix_workshop_requests_inspection_id", "workshop_requests", ["inspection_id"])
    op.create_index("ix_workshop_requests_customer_id", "workshop_requests", ["customer_id"])
    op.create_table(
        "workshop_quotes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("request_id", sa.Uuid(), sa.ForeignKey("workshop_requests.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workshop_id", sa.Uuid(), sa.ForeignKey("workshops.id"), nullable=False),
        sa.Column("status", sa.String(8), nullable=False),
        sa.Column("seen_at", moment),
        sa.Column("answered_at", moment),
        sa.Column("lines", JSONB(none_as_null=True)),
        sa.Column("total_minor", sa.BigInteger()),
        sa.Column("original_parts", sa.Boolean()),
        sa.Column("work_days", sa.SmallInteger()),
        sa.Column("pickup", sa.Boolean()),
        sa.Column("warranty_months", sa.SmallInteger()),
        sa.Column("message", sa.String(500)),
        sa.Column("valid_until", sa.Date()),
        sa.UniqueConstraint("request_id", "workshop_id", name="uq_workshop_quote_request"),
        sa.CheckConstraint("status IN ('sent', 'seen', 'quoted', 'declined')", name="ck_workshop_quote_status"),
        sa.CheckConstraint("status <> 'quoted' OR (answered_at IS NOT NULL AND lines IS NOT NULL AND total_minor > 0 "
                           "AND original_parts IS NOT NULL AND work_days >= 0 AND pickup IS NOT NULL "
                           "AND warranty_months >= 0 AND valid_until IS NOT NULL)", name="ck_workshop_quote_answer"),
    )
    op.create_index("ix_workshop_quotes_workshop_id", "workshop_quotes", ["workshop_id"])
    op.create_index("ix_workshop_quotes_waiting", "workshop_quotes", ["request_id"],
                    postgresql_where=sa.text("status IN ('sent', 'seen')"))
    op.create_foreign_key("fk_workshop_request_quote", "workshop_requests", "workshop_quotes", ["quote_id"], ["id"])
    op.create_table(
        "workshop_messages",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("quote_id", sa.Uuid(), sa.ForeignKey("workshop_quotes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("from_customer", sa.Boolean(), nullable=False),
        sa.Column("body", sa.String(1000), nullable=False),
        sa.Column("created_at", moment, nullable=False),
    )
    op.create_index("ix_workshop_messages_quote", "workshop_messages", ["quote_id", "created_at"])


def downgrade() -> None:
    op.drop_table("workshop_messages")
    op.drop_constraint("fk_workshop_request_quote", "workshop_requests", type_="foreignkey")
    for table in ("workshop_quotes", "workshop_requests", "workshop_watches", "workshop_images", "workshops"):
        op.drop_table(table)
