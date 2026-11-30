"""managed checkout and simulated payments

Revision ID: 0007_managed_checkout
Revises: 0006_inspection_reports
Create Date: 2026-11-29 23:41:14.945948
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0007_managed_checkout'
down_revision = '0006_inspection_reports'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'checkout_policies',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('market_id', sa.Uuid(), nullable=False),
        sa.Column('service_type_id', sa.Uuid(), nullable=False),
        sa.Column('vehicle_class_id', sa.Uuid(), nullable=False),
        sa.Column('modality', sa.String(length=8), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('rules', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_by', sa.Uuid(), nullable=False),
        sa.CheckConstraint("modality IN ('home', 'center') AND version > 0", name='ck_checkout_policy'),
        sa.ForeignKeyConstraint(['created_by'], ['users.id'], ),
        sa.ForeignKeyConstraint(['market_id'], ['markets.id'], ),
        sa.ForeignKeyConstraint(['service_type_id'], ['service_types.id'], ),
        sa.ForeignKeyConstraint(['vehicle_class_id'], ['vehicle_classes.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('market_id', 'service_type_id', 'vehicle_class_id', 'modality', 'version', name='uq_checkout_policy_version'),
    )
    op.create_table(
        'checkout_quotes',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('customer_id', sa.Uuid(), nullable=False),
        sa.Column('policy_id', sa.Uuid(), nullable=False),
        sa.Column('channel', sa.String(length=10), nullable=False),
        sa.Column('timing', sa.String(length=9), nullable=False),
        sa.Column('details', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('price', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('starts_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("channel IN ('automatic', 'direct') AND timing IN ('now', 'scheduled')", name='ck_checkout_quote_mode'),
        sa.ForeignKeyConstraint(['customer_id'], ['users.id'], ),
        sa.ForeignKeyConstraint(['policy_id'], ['checkout_policies.id'], ),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_checkout_quotes_customer_id'), 'checkout_quotes', ['customer_id'], unique=False)
    op.create_index(op.f('ix_checkout_quotes_expires_at'), 'checkout_quotes', ['expires_at'], unique=False)
    op.create_table(
        'checkout_dispatch_profiles',
        sa.Column('provider_id', sa.Uuid(), nullable=False),
        sa.Column('signals', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('updated_by', sa.Uuid(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['provider_id'], ['providers.id'], ),
        sa.ForeignKeyConstraint(['updated_by'], ['users.id'], ),
        sa.PrimaryKeyConstraint('provider_id'),
    )
    op.create_table(
        'checkout_settlements',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('provider_id', sa.Uuid(), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('amount_minor', sa.BigInteger(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_by', sa.Uuid(), nullable=False),
        sa.CheckConstraint('amount_minor > 0', name='ck_checkout_settlement_amount'),
        sa.ForeignKeyConstraint(['created_by'], ['users.id'], ),
        sa.ForeignKeyConstraint(['provider_id'], ['providers.id'], ),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_checkout_settlements_provider_id'), 'checkout_settlements', ['provider_id'], unique=False)
    op.create_table(
        'checkout_offers',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('checkout_id', sa.Uuid(), nullable=False),
        sa.Column('booking_quote_id', sa.Uuid(), nullable=False),
        sa.Column('provider_id', sa.Uuid(), nullable=False),
        sa.Column('rank', sa.Integer(), nullable=False),
        sa.Column('radius_index', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=12), nullable=False),
        sa.Column('notified_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('details', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.CheckConstraint("status IN ('queued', 'offered', 'accepted', 'declined', 'expired', 'withdrawn')", name='ck_checkout_offer_status'),
        sa.ForeignKeyConstraint(['booking_quote_id'], ['quotes.id'], ),
        sa.ForeignKeyConstraint(['checkout_id'], ['checkout_quotes.id'], ),
        sa.ForeignKeyConstraint(['provider_id'], ['providers.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('booking_quote_id'),
        sa.UniqueConstraint('checkout_id', 'provider_id', name='uq_checkout_offer_provider'),
    )
    op.create_index(op.f('ix_checkout_offers_checkout_id'), 'checkout_offers', ['checkout_id'], unique=False)
    op.create_index(op.f('ix_checkout_offers_provider_id'), 'checkout_offers', ['provider_id'], unique=False)
    op.create_index('uq_checkout_active_winner', 'checkout_offers', ['checkout_id'], unique=True, postgresql_where=sa.text("status = 'accepted'"))
    op.create_table(
        'checkouts',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('request_id', sa.Uuid(), nullable=True),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('next_action_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('deadline', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('searching', 'awaiting_assignment', 'assigned', 'cancelled', 'unfulfilled')", name='ck_checkout_status'),
        sa.ForeignKeyConstraint(['id'], ['checkout_quotes.id'], ),
        sa.ForeignKeyConstraint(['request_id'], ['inspection_requests.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('request_id'),
    )
    op.create_index('ix_checkout_due', 'checkouts', ['next_action_at'], unique=False, postgresql_where=sa.text('next_action_at IS NOT NULL'))
    op.create_table(
        'checkout_payments',
        sa.Column('checkout_id', sa.Uuid(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('amount_minor', sa.BigInteger(), nullable=False),
        sa.Column('captured_minor', sa.BigInteger(), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('provider_id', sa.Uuid(), nullable=True),
        sa.Column('reference', sa.Uuid(), nullable=False),
        sa.Column('authorized_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('reconciled_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('authorized', 'captured', 'released', 'refunded')", name='ck_checkout_payment_status'),
        sa.CheckConstraint('amount_minor > 0 AND captured_minor BETWEEN 0 AND amount_minor', name='ck_checkout_payment_amount'),
        sa.ForeignKeyConstraint(['checkout_id'], ['checkouts.id'], ),
        sa.ForeignKeyConstraint(['provider_id'], ['providers.id'], ),
        sa.PrimaryKeyConstraint('checkout_id'),
        sa.UniqueConstraint('reference'),
    )
    op.create_index(op.f('ix_checkout_payments_provider_id'), 'checkout_payments', ['provider_id'], unique=False)
    op.create_table(
        'checkout_payment_entries',
        sa.Column('checkout_id', sa.Uuid(), nullable=False),
        sa.Column('kind', sa.String(length=20), nullable=False),
        sa.Column('amount_minor', sa.BigInteger(), nullable=False),
        sa.Column('processor_minor', sa.BigInteger(), nullable=False),
        sa.Column('provider_minor', sa.BigInteger(), nullable=False),
        sa.Column('platform_minor', sa.BigInteger(), nullable=False),
        sa.Column('processing_minor', sa.BigInteger(), nullable=False),
        sa.Column('tax_minor', sa.BigInteger(), nullable=False),
        sa.Column('settlement_id', sa.Uuid(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('amount_minor >= 0 AND processor_minor = provider_minor + platform_minor + processing_minor + tax_minor', name='ck_checkout_entry_balanced'),
        sa.ForeignKeyConstraint(['checkout_id'], ['checkout_payments.checkout_id'], ),
        sa.ForeignKeyConstraint(['settlement_id'], ['checkout_settlements.id'], ),
        sa.PrimaryKeyConstraint('checkout_id', 'kind'),
    )
    op.create_index(op.f('ix_checkout_payment_entries_settlement_id'), 'checkout_payment_entries', ['settlement_id'], unique=False)
    op.add_column("evaluator_profiles", sa.Column(
        "capabilities", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False,
    ))
    op.add_column('quotes', sa.Column('service_minor', sa.BigInteger(), server_default='0', nullable=False))
    op.add_column('quotes', sa.Column('extras_minor', sa.BigInteger(), server_default='0', nullable=False))
    op.drop_constraint("ck_quote_amounts", "quotes", type_="check")
    op.create_check_constraint(
        "ck_quote_amounts", "quotes",
        "total_minor = base_minor + travel_minor + service_minor + extras_minor + tax_minor AND "
        "base_minor > 0 AND travel_minor >= 0 AND service_minor >= 0 AND extras_minor >= 0 "
        "AND tax_minor >= 0 AND distance_meters >= 0",
    )
    op.alter_column("inspection_requests", "cancelled_by_kind", existing_type=sa.String(8), type_=sa.String(9))
    cancellation_constraint(allow_evaluator=True)
    op.execute(
        "CREATE FUNCTION reject_checkout_snapshot_mutation() RETURNS trigger LANGUAGE plpgsql AS $$ "
        "BEGIN RAISE EXCEPTION 'Checkout history is immutable' USING ERRCODE = 'check_violation'; END; $$"
    )
    for table in ("checkout_policies", "checkout_quotes", "checkout_payment_entries"):
        op.execute(
            f"CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION reject_checkout_snapshot_mutation()"
        )


def cancellation_constraint(*, allow_evaluator: bool) -> None:
    actors = "'customer', 'company', 'evaluator'" if allow_evaluator else "'customer', 'company'"
    op.drop_constraint("ck_inspection_request_cancellation", "inspection_requests", type_="check")
    op.create_check_constraint(
        "ck_inspection_request_cancellation", "inspection_requests",
        "(status = 'cancelled' AND cancelled_at IS NOT NULL AND cancelled_by IS NOT NULL "
        f"AND cancelled_by_kind IS NOT NULL AND cancelled_by_kind IN ({actors})) OR "
        "(status <> 'cancelled' AND cancelled_at IS NULL AND cancelled_by IS NULL "
        "AND cancelled_by_kind IS NULL AND cancellation_reason IS NULL)",
    )


def downgrade() -> None:
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM checkouts) THEN "
        "RAISE EXCEPTION 'Cannot remove checkout history after payments have been recorded'; "
        "END IF; END; $$"
    )
    cancellation_constraint(allow_evaluator=False)
    op.alter_column("inspection_requests", "cancelled_by_kind", existing_type=sa.String(9), type_=sa.String(8))
    op.drop_constraint("ck_quote_amounts", "quotes", type_="check")
    op.create_check_constraint(
        "ck_quote_amounts", "quotes",
        "total_minor = base_minor + travel_minor + tax_minor AND "
        "base_minor > 0 AND travel_minor >= 0 AND tax_minor >= 0 AND distance_meters >= 0",
    )
    op.drop_column("evaluator_profiles", "capabilities")
    op.drop_column('quotes', 'extras_minor')
    op.drop_column('quotes', 'service_minor')
    op.drop_index(op.f('ix_checkout_payment_entries_settlement_id'), table_name='checkout_payment_entries')
    op.drop_table('checkout_payment_entries')
    op.drop_index(op.f('ix_checkout_payments_provider_id'), table_name='checkout_payments')
    op.drop_table('checkout_payments')
    op.drop_index('ix_checkout_due', table_name='checkouts', postgresql_where=sa.text('next_action_at IS NOT NULL'))
    op.drop_table('checkouts')
    op.drop_index('uq_checkout_active_winner', table_name='checkout_offers', postgresql_where=sa.text("status = 'accepted'"))
    op.drop_index(op.f('ix_checkout_offers_provider_id'), table_name='checkout_offers')
    op.drop_index(op.f('ix_checkout_offers_checkout_id'), table_name='checkout_offers')
    op.drop_table('checkout_offers')
    op.drop_index(op.f('ix_checkout_settlements_provider_id'), table_name='checkout_settlements')
    op.drop_table('checkout_settlements')
    op.drop_table('checkout_dispatch_profiles')
    op.drop_index(op.f('ix_checkout_quotes_expires_at'), table_name='checkout_quotes')
    op.drop_index(op.f('ix_checkout_quotes_customer_id'), table_name='checkout_quotes')
    op.drop_table('checkout_quotes')
    op.drop_table('checkout_policies')
    op.execute("DROP FUNCTION reject_checkout_snapshot_mutation()")
