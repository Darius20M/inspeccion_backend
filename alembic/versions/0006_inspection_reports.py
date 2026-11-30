"""Add versioned inspections, private evidence and report jobs."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = '0006_inspection_reports'
down_revision = '0005_independent_dispatch'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'inspection_templates',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('service_type_id', sa.Uuid(), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('title', sa.String(length=120), nullable=False),
        sa.Column('fields', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('required_photos', sa.Integer(), nullable=False),
        sa.Column('current', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('required_photos BETWEEN 0 AND 20', name='ck_inspection_template_photos'),
        sa.CheckConstraint('version > 0', name='ck_inspection_template_version'),
        sa.ForeignKeyConstraint(['service_type_id'], ['service_types.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('service_type_id', 'version', name='uq_inspection_template_version')
    )
    op.create_index('uq_inspection_template_current', 'inspection_templates', ['service_type_id'], unique=True, postgresql_where=sa.text('current'))
    op.create_table(
        'inspections',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('booking_id', sa.Uuid(), nullable=False),
        sa.Column('template_id', sa.Uuid(), nullable=False),
        sa.Column('service_name', sa.String(length=120), nullable=False),
        sa.Column('vehicle_class_name', sa.String(length=120), nullable=False),
        sa.Column('status', sa.String(length=12), nullable=False),
        sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('answers', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('notes', sa.String(length=2000), nullable=True),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('submitted_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("(status = 'draft' AND submitted_at IS NULL) OR (status = 'submitted' AND submitted_at IS NOT NULL)", name='ck_inspection_status'),
        sa.CheckConstraint('revision > 0', name='ck_inspection_revision'),
        sa.ForeignKeyConstraint(['booking_id'], ['bookings.id'], ),
        sa.ForeignKeyConstraint(['template_id'], ['inspection_templates.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('booking_id')
    )
    op.create_table(
        'inspection_evidence',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('inspection_id', sa.Uuid(), nullable=False),
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('source_mime', sa.String(length=32), nullable=False),
        sa.Column('source_size', sa.Integer(), nullable=False),
        sa.Column('source_sha256', sa.String(length=64), nullable=False),
        sa.Column('caption', sa.String(length=250), nullable=True),
        sa.Column('status', sa.String(length=12), nullable=False),
        sa.Column('uploaded_size', sa.Integer(), nullable=True),
        sa.Column('verified_sha256', sa.String(length=64), nullable=True),
        sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('upload_expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('cleanup_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status <> 'verified' OR (verified_at IS NOT NULL AND uploaded_size IS NOT NULL "
                           "AND verified_sha256 IS NOT NULL)", name='ck_evidence_verified'),
        sa.CheckConstraint("status IN ('uploading', 'verified', 'removed')", name='ck_evidence_status'),
        sa.CheckConstraint('source_size BETWEEN 1 AND 8388608', name='ck_evidence_source_size'),
        sa.ForeignKeyConstraint(['inspection_id'], ['inspections.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('inspection_id', 'client_id', name='uq_evidence_client_id')
    )
    op.create_index('ix_evidence_cleanup', 'inspection_evidence', ['cleanup_at'], unique=False, postgresql_where=sa.text('cleanup_at IS NOT NULL'))
    op.create_index(op.f('ix_inspection_evidence_inspection_id'), 'inspection_evidence', ['inspection_id'], unique=False)
    op.create_table(
        'inspection_reports',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('inspection_id', sa.Uuid(), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=8), nullable=False),
        sa.Column('attempts', sa.Integer(), nullable=False),
        sa.Column('next_attempt_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('ready_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('size_bytes', sa.Integer(), nullable=True),
        sa.Column('sha256', sa.String(length=64), nullable=True),
        sa.CheckConstraint("(status = 'ready' AND ready_at IS NOT NULL AND size_bytes IS NOT NULL AND sha256 IS NOT NULL) OR (status <> 'ready' AND ready_at IS NULL AND size_bytes IS NULL AND sha256 IS NULL)", name='ck_inspection_report_artifact'),
        sa.CheckConstraint("status IN ('pending', 'ready', 'failed')", name='ck_inspection_report_status'),
        sa.CheckConstraint('version > 0 AND attempts >= 0', name='ck_inspection_report_counts'),
        sa.ForeignKeyConstraint(['inspection_id'], ['inspections.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('inspection_id', 'version', name='uq_inspection_report_version')
    )
    op.create_index('ix_inspection_report_pending', 'inspection_reports', ['next_attempt_at'], unique=False, postgresql_where=sa.text("status = 'pending'"))


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM inspection_templates) THEN
                RAISE EXCEPTION 'Downgrade requires removal or migration of inspection data';
            END IF;
        END $$;
    """)
    op.drop_index('ix_inspection_report_pending', table_name='inspection_reports', postgresql_where=sa.text("status = 'pending'"))
    op.drop_table('inspection_reports')
    op.drop_index(op.f('ix_inspection_evidence_inspection_id'), table_name='inspection_evidence')
    op.drop_index('ix_evidence_cleanup', table_name='inspection_evidence', postgresql_where=sa.text('cleanup_at IS NOT NULL'))
    op.drop_table('inspection_evidence')
    op.drop_table('inspections')
    op.drop_index('uq_inspection_template_current', table_name='inspection_templates', postgresql_where=sa.text('current'))
    op.drop_table('inspection_templates')
