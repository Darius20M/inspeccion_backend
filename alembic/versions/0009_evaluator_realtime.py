"""Evaluator presence, single-use socket tickets and opt-in development requests."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0009_evaluator_realtime"
down_revision = "0008_company_team"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("evaluator_search_presence",
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("search_id", sa.Uuid(), nullable=False, unique=True),
        sa.Column("session_id", sa.Uuid(), sa.ForeignKey("auth_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("latitude", sa.Float(), nullable=False), sa.Column("longitude", sa.Float(), nullable=False),
        sa.Column("radius_km", sa.Integer(), nullable=False), sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("assignment", postgresql.JSONB()),
        sa.CheckConstraint("latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180", name="ck_evaluator_presence_position"),
        sa.CheckConstraint("radius_km BETWEEN 1 AND 50", name="ck_evaluator_presence_radius"))
    op.create_table("evaluator_socket_tickets",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("session_id", sa.Uuid(), sa.ForeignKey("auth_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False))
    op.create_index("ix_evaluator_socket_tickets_expires_at", "evaluator_socket_tickets", ["expires_at"])
    op.create_table("evaluator_test_requests",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("evaluator_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("customer_name", sa.String(60), nullable=False), sa.Column("vehicle", sa.String(100), nullable=False),
        sa.Column("latitude", sa.Float(), nullable=False), sa.Column("longitude", sa.Float(), nullable=False),
        sa.Column("amount_minor", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False), sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True)), sa.Column("declined", sa.Boolean(), nullable=False),
        sa.CheckConstraint("latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180 AND amount_minor >= 0", name="ck_evaluator_test_request"))
    op.create_index("ix_evaluator_test_inbox", "evaluator_test_requests", ["evaluator_id", "expires_at"])
    op.execute("""CREATE FUNCTION evaluator_realtime_changed() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN PERFORM pg_notify('evaluator_realtime', 'refresh'); RETURN NULL; END $$""")
    for table in ("checkout_offers", "checkouts", "evaluator_test_requests"):
        op.execute(f"CREATE TRIGGER evaluator_realtime_changed AFTER INSERT OR UPDATE OR DELETE ON {table} FOR EACH STATEMENT EXECUTE FUNCTION evaluator_realtime_changed()")


def downgrade():
    for table in ("checkout_offers", "checkouts", "evaluator_test_requests"):
        op.execute(f"DROP TRIGGER evaluator_realtime_changed ON {table}")
    op.execute("DROP FUNCTION evaluator_realtime_changed()")
    op.drop_table("evaluator_test_requests")
    op.drop_table("evaluator_socket_tickets")
    op.drop_table("evaluator_search_presence")
