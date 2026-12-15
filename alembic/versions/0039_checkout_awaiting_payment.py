"""Add the scheduled checkout state for deferred payment."""
from alembic import op

revision = "0039_checkout_awaiting_payment"
down_revision = "0038_dlocal_go_sandbox"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_checkout_status", "checkouts", type_="check")
    op.create_check_constraint("ck_checkout_status", "checkouts", "status IN ('searching', 'awaiting_payment', "
                               "'awaiting_assignment', 'awaiting_customer', 'assigned', 'cancelled', 'unfulfilled')")


def downgrade() -> None:
    op.drop_constraint("ck_checkout_status", "checkouts", type_="check")
    op.create_check_constraint("ck_checkout_status", "checkouts", "status IN ('searching', 'awaiting_assignment', "
                               "'awaiting_customer', 'assigned', 'cancelled', 'unfulfilled')")
