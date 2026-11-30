"""Persist company inspection requests and confirmed reservations."""

import sqlalchemy as sa

from alembic import op

revision = '0004_company_bookings'
down_revision = '0003_catalog_pricing'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'inspection_requests',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('quote_id', sa.Uuid(), nullable=False),
        sa.Column('company_id', sa.Uuid(), nullable=False),
        sa.Column('provider_name', sa.String(length=120), nullable=False),
        sa.Column('status', sa.String(length=24), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('cancelled_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('cancelled_by', sa.Uuid(), nullable=True),
        sa.Column('cancelled_by_kind', sa.String(length=8), nullable=True),
        sa.Column('cancellation_reason', sa.String(length=250), nullable=True),
        sa.CheckConstraint("(status = 'cancelled' AND cancelled_at IS NOT NULL AND cancelled_by IS NOT NULL AND cancelled_by_kind IS NOT NULL AND cancelled_by_kind IN ('customer', 'company')) OR (status <> 'cancelled' AND cancelled_at IS NULL AND cancelled_by IS NULL AND cancelled_by_kind IS NULL AND cancellation_reason IS NULL)", name='ck_inspection_request_cancellation'),
        sa.CheckConstraint("status IN ('awaiting_assignment', 'confirmed', 'cancelled')", name='ck_inspection_request_status'),
        sa.ForeignKeyConstraint(['cancelled_by'], ['users.id'], ),
        sa.ForeignKeyConstraint(['company_id'], ['companies.id'], ),
        sa.ForeignKeyConstraint(['quote_id'], ['quotes.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('quote_id')
    )
    op.create_index('ix_inspection_requests_company_created', 'inspection_requests', ['company_id', 'created_at', 'id'], unique=False)
    op.create_table(
        'bookings',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('request_id', sa.Uuid(), nullable=False),
        sa.Column('calendar_block_id', sa.Uuid(), nullable=False),
        sa.Column('evaluator_name', sa.String(length=120), nullable=False),
        sa.Column('confirmed_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['calendar_block_id'], ['calendar_blocks.id'], ),
        sa.ForeignKeyConstraint(['request_id'], ['inspection_requests.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('calendar_block_id'),
        sa.UniqueConstraint('request_id')
    )


def downgrade() -> None:
    op.drop_table('bookings')
    op.drop_index('ix_inspection_requests_company_created', table_name='inspection_requests')
    op.drop_table('inspection_requests')
