"""Create catalog, provider pricing, availability and quote tables."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = '0003_catalog_pricing'
down_revision = '0002_auth_login_backoff'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    op.create_table(
        'markets',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('country_code', sa.String(length=2), nullable=False),
        sa.Column('code', sa.String(length=40), nullable=False),
        sa.Column('name', sa.String(length=120), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('timezone', sa.String(length=64), nullable=False),
        sa.Column('active', sa.Boolean(), nullable=False),
        sa.Column('estimate_min_samples', sa.Integer(), nullable=False),
        sa.Column('policy_version', sa.Integer(), nullable=False),
        sa.CheckConstraint('estimate_min_samples BETWEEN 2 AND 12', name='ck_market_sample_count'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('country_code', 'code', name='uq_market_country_code')
    )
    op.create_table(
        'service_types',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('code', sa.String(length=40), nullable=False),
        sa.Column('name', sa.String(length=120), nullable=False),
        sa.Column('description', sa.String(length=500), nullable=False),
        sa.Column('default_duration_minutes', sa.Integer(), nullable=False),
        sa.Column('active', sa.Boolean(), nullable=False),
        sa.CheckConstraint('default_duration_minutes BETWEEN 5 AND 480', name='ck_service_duration'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('code')
    )
    op.create_table(
        'vehicle_classes',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('code', sa.String(length=40), nullable=False),
        sa.Column('name', sa.String(length=120), nullable=False),
        sa.Column('active', sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('code')
    )
    op.create_table(
        'travel_policies',
        sa.Column('market_id', sa.Uuid(), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('included_meters', sa.Integer(), nullable=False),
        sa.Column('per_km_minor', sa.Integer(), nullable=False),
        sa.Column('tax_bps', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('included_meters >= 0 AND per_km_minor >= 0', name='ck_travel_policy_amounts'),
        sa.CheckConstraint('tax_bps BETWEEN 0 AND 10000', name='ck_travel_policy_tax'),
        sa.ForeignKeyConstraint(['market_id'], ['markets.id'], ),
        sa.PrimaryKeyConstraint('market_id', 'version')
    )
    op.create_table(
        'evaluator_availability',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('evaluator_id', sa.Uuid(), nullable=False),
        sa.Column('company_id', sa.Uuid(), nullable=True),
        sa.Column('hours', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(['company_id'], ['companies.id'], ),
        sa.ForeignKeyConstraint(['evaluator_id'], ['evaluator_profiles.user_id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('evaluator_id', 'company_id', name='uq_availability_evaluator_company')
    )
    op.create_index(op.f('ix_evaluator_availability_evaluator_id'), 'evaluator_availability', ['evaluator_id'], unique=False)
    op.create_index('uq_availability_independent', 'evaluator_availability', ['evaluator_id'], unique=True, postgresql_where=sa.text('company_id IS NULL'))
    op.create_table(
        'providers',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('market_id', sa.Uuid(), nullable=False),
        sa.Column('evaluator_id', sa.Uuid(), nullable=True),
        sa.Column('company_id', sa.Uuid(), nullable=True),
        sa.Column('display_name', sa.String(length=120), nullable=False),
        sa.Column('active', sa.Boolean(), nullable=False),
        sa.CheckConstraint('(evaluator_id IS NULL) <> (company_id IS NULL)', name='ck_provider_identity'),
        sa.ForeignKeyConstraint(['company_id'], ['companies.id'], ),
        sa.ForeignKeyConstraint(['evaluator_id'], ['evaluator_profiles.user_id'], ),
        sa.ForeignKeyConstraint(['market_id'], ['markets.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('company_id'),
        sa.UniqueConstraint('evaluator_id')
    )
    op.create_index(op.f('ix_providers_market_id'), 'providers', ['market_id'], unique=False)
    op.create_table(
        'centers',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('provider_id', sa.Uuid(), nullable=False),
        sa.Column('name', sa.String(length=120), nullable=False),
        sa.Column('address', sa.String(length=240), nullable=False),
        sa.Column('latitude', sa.Float(), nullable=False),
        sa.Column('longitude', sa.Float(), nullable=False),
        sa.Column('capacity', sa.Integer(), nullable=False),
        sa.Column('hours', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('active', sa.Boolean(), nullable=False),
        sa.CheckConstraint('capacity BETWEEN 1 AND 100', name='ck_center_capacity'),
        sa.CheckConstraint('latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180', name='ck_center_coordinates'),
        sa.ForeignKeyConstraint(['provider_id'], ['providers.id'], ),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_centers_provider_id'), 'centers', ['provider_id'], unique=False)
    op.create_table(
        'provider_home_coverage',
        sa.Column('provider_id', sa.Uuid(), nullable=False),
        sa.Column('latitude', sa.Float(), nullable=False),
        sa.Column('longitude', sa.Float(), nullable=False),
        sa.Column('max_drive_meters', sa.Integer(), nullable=False),
        sa.CheckConstraint('latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180', name='ck_home_coverage_coordinates'),
        sa.CheckConstraint('max_drive_meters BETWEEN 100 AND 200000', name='ck_home_coverage_distance'),
        sa.ForeignKeyConstraint(['provider_id'], ['providers.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('provider_id')
    )
    op.create_table(
        'provider_rates',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('provider_id', sa.Uuid(), nullable=False),
        sa.Column('service_type_id', sa.Uuid(), nullable=False),
        sa.Column('vehicle_class_id', sa.Uuid(), nullable=False),
        sa.Column('modality', sa.String(length=8), nullable=False),
        sa.Column('current_version', sa.Integer(), nullable=False),
        sa.CheckConstraint("modality IN ('home', 'center')", name='ck_provider_rate_modality'),
        sa.ForeignKeyConstraint(['provider_id'], ['providers.id'], ),
        sa.ForeignKeyConstraint(['service_type_id'], ['service_types.id'], ),
        sa.ForeignKeyConstraint(['vehicle_class_id'], ['vehicle_classes.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('provider_id', 'service_type_id', 'vehicle_class_id', 'modality', name='uq_provider_rate_dimensions')
    )
    op.create_index(op.f('ix_provider_rates_provider_id'), 'provider_rates', ['provider_id'], unique=False)
    op.create_table(
        'calendar_blocks',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('evaluator_id', sa.Uuid(), nullable=False),
        sa.Column('center_id', sa.Uuid(), nullable=True),
        sa.Column('starts_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('ends_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('status', sa.String(length=12), nullable=False),
        sa.Column('source', sa.String(length=8), nullable=False),
        postgresql.ExcludeConstraint((sa.column('evaluator_id'), '='), (sa.text("tstzrange(starts_at, ends_at, '[)')"), '&&'), where=sa.text("status IN ('held', 'confirmed', 'in_progress')"), using='gist', name='ex_calendar_evaluator_overlap'),
        sa.CheckConstraint("(status <> 'held' OR expires_at IS NOT NULL) AND (source = 'booking' OR (source = 'manual' AND center_id IS NULL))", name='ck_calendar_block_source'),
        sa.CheckConstraint("status IN ('held', 'confirmed', 'in_progress', 'cancelled', 'completed')", name='ck_calendar_block_status'),
        sa.CheckConstraint('starts_at < ends_at', name='ck_calendar_block_interval'),
        sa.ForeignKeyConstraint(['center_id'], ['centers.id'], ),
        sa.ForeignKeyConstraint(['evaluator_id'], ['evaluator_profiles.user_id'], ),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_calendar_blocks_center_id'), 'calendar_blocks', ['center_id'], unique=False)
    op.create_index(op.f('ix_calendar_blocks_evaluator_id'), 'calendar_blocks', ['evaluator_id'], unique=False)
    op.create_table(
        'center_services',
        sa.Column('center_id', sa.Uuid(), nullable=False),
        sa.Column('service_type_id', sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(['center_id'], ['centers.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['service_type_id'], ['service_types.id'], ),
        sa.PrimaryKeyConstraint('center_id', 'service_type_id')
    )
    op.create_table(
        'provider_rate_versions',
        sa.Column('rate_id', sa.Uuid(), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('base_minor', sa.BigInteger(), nullable=False),
        sa.Column('duration_minutes', sa.Integer(), nullable=False),
        sa.Column('active', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('base_minor BETWEEN 1 AND 100000000', name='ck_rate_amount'),
        sa.CheckConstraint('duration_minutes BETWEEN 5 AND 480', name='ck_rate_duration'),
        sa.ForeignKeyConstraint(['rate_id'], ['provider_rates.id'], ),
        sa.PrimaryKeyConstraint('rate_id', 'version')
    )
    op.create_table(
        'quotes',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('customer_id', sa.Uuid(), nullable=False),
        sa.Column('rate_id', sa.Uuid(), nullable=False),
        sa.Column('rate_version', sa.Integer(), nullable=False),
        sa.Column('market_id', sa.Uuid(), nullable=False),
        sa.Column('policy_version', sa.Integer(), nullable=False),
        sa.Column('center_id', sa.Uuid(), nullable=True),
        sa.Column('center_snapshot', postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column('destination_latitude', sa.Float(), nullable=True),
        sa.Column('destination_longitude', sa.Float(), nullable=True),
        sa.Column('base_minor', sa.BigInteger(), nullable=False),
        sa.Column('travel_minor', sa.BigInteger(), nullable=False),
        sa.Column('tax_minor', sa.BigInteger(), nullable=False),
        sa.Column('total_minor', sa.BigInteger(), nullable=False),
        sa.Column('distance_meters', sa.Integer(), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('starts_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('ends_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "(center_id IS NOT NULL AND center_snapshot IS NOT NULL "
            "AND destination_latitude IS NULL AND destination_longitude IS NULL) OR "
            "(center_id IS NULL AND center_snapshot IS NULL "
            "AND destination_latitude IS NOT NULL AND destination_longitude IS NOT NULL)",
            name='ck_quote_destination',
        ),
        sa.CheckConstraint('total_minor = base_minor + travel_minor + tax_minor AND base_minor > 0 AND travel_minor >= 0 AND tax_minor >= 0 AND distance_meters >= 0', name='ck_quote_amounts'),
        sa.ForeignKeyConstraint(['center_id'], ['centers.id'], ),
        sa.ForeignKeyConstraint(['customer_id'], ['users.id'], ),
        sa.ForeignKeyConstraint(['market_id', 'policy_version'], ['travel_policies.market_id', 'travel_policies.version'], ),
        sa.ForeignKeyConstraint(['rate_id', 'rate_version'], ['provider_rate_versions.rate_id', 'provider_rate_versions.version'], ),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_quotes_customer_id'), 'quotes', ['customer_id'], unique=False)
    op.create_index(op.f('ix_quotes_expires_at'), 'quotes', ['expires_at'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_quotes_expires_at'), table_name='quotes')
    op.drop_index(op.f('ix_quotes_customer_id'), table_name='quotes')
    op.drop_table('quotes')
    op.drop_table('provider_rate_versions')
    op.drop_table('center_services')
    op.drop_index(op.f('ix_calendar_blocks_evaluator_id'), table_name='calendar_blocks')
    op.drop_index(op.f('ix_calendar_blocks_center_id'), table_name='calendar_blocks')
    op.drop_table('calendar_blocks')
    op.drop_index(op.f('ix_provider_rates_provider_id'), table_name='provider_rates')
    op.drop_table('provider_rates')
    op.drop_table('provider_home_coverage')
    op.drop_index(op.f('ix_centers_provider_id'), table_name='centers')
    op.drop_table('centers')
    op.drop_index(op.f('ix_providers_market_id'), table_name='providers')
    op.drop_table('providers')
    op.drop_index('uq_availability_independent', table_name='evaluator_availability', postgresql_where=sa.text('company_id IS NULL'))
    op.drop_index(op.f('ix_evaluator_availability_evaluator_id'), table_name='evaluator_availability')
    op.drop_table('evaluator_availability')
    op.drop_table('travel_policies')
    op.drop_table('vehicle_classes')
    op.drop_table('service_types')
    op.drop_table('markets')
