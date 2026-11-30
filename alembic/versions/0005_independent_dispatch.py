"""Add scheduled independent requests, invitations and proposals."""

import sqlalchemy as sa

from alembic import op

revision = '0005_independent_dispatch'
down_revision = '0004_company_bookings'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_inspection_request_status", "inspection_requests", type_="check")
    op.create_table(
        'independent_requests',
        sa.Column('request_id', sa.Uuid(), nullable=False),
        sa.Column('customer_id', sa.Uuid(), nullable=False),
        sa.Column('market_id', sa.Uuid(), nullable=False),
        sa.Column('service_type_id', sa.Uuid(), nullable=False),
        sa.Column('vehicle_class_id', sa.Uuid(), nullable=False),
        sa.Column('modality', sa.String(length=8), nullable=False),
        sa.Column('latitude', sa.Float(), nullable=True),
        sa.Column('longitude', sa.Float(), nullable=True),
        sa.Column('starts_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('closes_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('dispatch_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('candidate_offset', sa.Integer(), nullable=False),
        sa.CheckConstraint('candidate_offset >= 0', name='ck_independent_candidate_offset'),
        sa.Column('key_hash', sa.String(length=64), nullable=False),
        sa.Column('input_hash', sa.String(length=64), nullable=False),
        sa.CheckConstraint("(modality = 'home' AND latitude IS NOT NULL AND longitude IS NOT NULL AND latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180) OR (modality = 'center' AND latitude IS NULL AND longitude IS NULL)", name='ck_independent_destination'),
        sa.CheckConstraint('closes_at <= starts_at', name='ck_independent_deadline'),
        sa.ForeignKeyConstraint(['customer_id'], ['users.id'], ),
        sa.ForeignKeyConstraint(['market_id'], ['markets.id'], ),
        sa.ForeignKeyConstraint(['request_id'], ['inspection_requests.id'], ),
        sa.ForeignKeyConstraint(['service_type_id'], ['service_types.id'], ),
        sa.ForeignKeyConstraint(['vehicle_class_id'], ['vehicle_classes.id'], ),
        sa.PrimaryKeyConstraint('request_id'),
        sa.UniqueConstraint('customer_id', 'key_hash', name='uq_independent_customer_key')
    )
    op.create_index(op.f('ix_independent_requests_customer_id'), 'independent_requests', ['customer_id'], unique=False)
    op.create_index(op.f('ix_independent_requests_dispatch_at'), 'independent_requests', ['dispatch_at'], unique=False)
    op.create_table(
        'dispatch_invitations',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('request_id', sa.Uuid(), nullable=False),
        sa.Column('evaluator_id', sa.Uuid(), nullable=False),
        sa.Column('provider_id', sa.Uuid(), nullable=False),
        sa.Column('center_id', sa.Uuid(), nullable=True),
        sa.Column('preview_quote_id', sa.Uuid(), nullable=True),
        sa.Column('status', sa.String(length=12), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('pending', 'declined', 'submitted', 'expired', 'closed')", name='ck_dispatch_invitation_status'),
        sa.ForeignKeyConstraint(['center_id'], ['centers.id'], ),
        sa.ForeignKeyConstraint(['evaluator_id'], ['evaluator_profiles.user_id'], ),
        sa.ForeignKeyConstraint(['preview_quote_id'], ['quotes.id'], ),
        sa.ForeignKeyConstraint(['provider_id'], ['providers.id'], ),
        sa.ForeignKeyConstraint(['request_id'], ['independent_requests.request_id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('preview_quote_id'),
        sa.UniqueConstraint('request_id', 'evaluator_id', name='uq_dispatch_request_evaluator'),
        sa.UniqueConstraint('request_id', 'provider_id', name='uq_dispatch_request_provider')
    )
    op.create_index(op.f('ix_dispatch_invitations_evaluator_id'), 'dispatch_invitations', ['evaluator_id'], unique=False)
    op.create_table(
        'proposals',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('request_id', sa.Uuid(), nullable=False),
        sa.Column('invitation_id', sa.Uuid(), nullable=False),
        sa.Column('provider_id', sa.Uuid(), nullable=False),
        sa.Column('quote_id', sa.Uuid(), nullable=False),
        sa.Column('provider_name', sa.String(length=120), nullable=False),
        sa.Column('slot', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=12), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('active', 'accepted', 'discarded', 'expired', 'unavailable', 'closed')", name='ck_proposal_status'),
        sa.CheckConstraint('created_at < expires_at', name='ck_proposal_deadline'),
        sa.CheckConstraint('slot BETWEEN 1 AND 5', name='ck_proposal_slot'),
        sa.ForeignKeyConstraint(['invitation_id'], ['dispatch_invitations.id'], ),
        sa.ForeignKeyConstraint(['provider_id'], ['providers.id'], ),
        sa.ForeignKeyConstraint(['quote_id'], ['quotes.id'], ),
        sa.ForeignKeyConstraint(['request_id'], ['independent_requests.request_id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('invitation_id'),
        sa.UniqueConstraint('quote_id'),
        sa.UniqueConstraint('request_id', 'provider_id', name='uq_proposal_request_provider')
    )
    op.create_index('uq_proposal_active_slot', 'proposals', ['request_id', 'slot'], unique=True, postgresql_where=sa.text("status = 'active'"))
    op.alter_column('inspection_requests', 'quote_id',
               existing_type=sa.UUID(),
               nullable=True)
    op.alter_column('inspection_requests', 'company_id',
               existing_type=sa.UUID(),
               nullable=True)
    op.alter_column('inspection_requests', 'provider_name',
               existing_type=sa.VARCHAR(length=120),
               nullable=True)
    op.create_check_constraint(
        "ck_inspection_request_channel", "inspection_requests",
        "(company_id IS NOT NULL AND quote_id IS NOT NULL AND provider_name IS NOT NULL "
        "AND status IN ('awaiting_assignment', 'confirmed', 'cancelled')) OR "
        "(company_id IS NULL AND ((quote_id IS NULL AND provider_name IS NULL "
        "AND status IN ('collecting', 'expired', 'cancelled')) OR "
        "(quote_id IS NOT NULL AND provider_name IS NOT NULL AND status IN ('confirmed', 'cancelled'))))",
    )


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM independent_requests) THEN
                RAISE EXCEPTION 'Downgrade requires removal or migration of independent requests';
            END IF;
        END $$;
    """)
    op.drop_constraint("ck_inspection_request_channel", "inspection_requests", type_="check")
    op.alter_column('inspection_requests', 'provider_name',
               existing_type=sa.VARCHAR(length=120),
               nullable=False)
    op.alter_column('inspection_requests', 'company_id',
               existing_type=sa.UUID(),
               nullable=False)
    op.alter_column('inspection_requests', 'quote_id',
               existing_type=sa.UUID(),
               nullable=False)
    op.drop_index('uq_proposal_active_slot', table_name='proposals', postgresql_where=sa.text("status = 'active'"))
    op.drop_table('proposals')
    op.drop_index(op.f('ix_dispatch_invitations_evaluator_id'), table_name='dispatch_invitations')
    op.drop_table('dispatch_invitations')
    op.drop_index(op.f('ix_independent_requests_dispatch_at'), table_name='independent_requests')
    op.drop_index(op.f('ix_independent_requests_customer_id'), table_name='independent_requests')
    op.drop_table('independent_requests')
    op.create_check_constraint(
        "ck_inspection_request_status", "inspection_requests",
        "status IN ('awaiting_assignment', 'confirmed', 'cancelled')",
    )
