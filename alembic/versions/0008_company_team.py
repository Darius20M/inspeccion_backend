"""Track company invitation outcomes."""

from alembic import op
import sqlalchemy as sa

revision = "0008_company_team"
down_revision = "0007_managed_checkout"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("company_invitations", sa.Column("closure", sa.String(12)))
    op.create_check_constraint(
        "ck_company_invitation_closure",
        "company_invitations",
        "closure IS NULL OR (closed_at IS NOT NULL AND closure IN ('accepted', 'revoked', 'superseded'))",
    )


def downgrade() -> None:
    op.drop_constraint("ck_company_invitation_closure", "company_invitations", type_="check")
    op.drop_column("company_invitations", "closure")
