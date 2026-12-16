"""Allow quote detail updates needed for cancellation acceptance."""

from alembic import op

revision = "0046_quote_acceptance_updates"
down_revision = "0045_card_tier"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION allow_checkout_quote_policy_updates() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
          old_core jsonb;
          new_core jsonb;
        BEGIN
          IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'Checkout history is immutable' USING ERRCODE = 'check_violation';
          END IF;
          -- expires_at may change for scheduled payment windows.
          IF NEW.id IS DISTINCT FROM OLD.id
             OR NEW.customer_id IS DISTINCT FROM OLD.customer_id
             OR NEW.policy_id IS DISTINCT FROM OLD.policy_id
             OR NEW.channel IS DISTINCT FROM OLD.channel
             OR NEW.timing IS DISTINCT FROM OLD.timing
             OR NEW.price IS DISTINCT FROM OLD.price
             OR NEW.starts_at IS DISTINCT FROM OLD.starts_at
             OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
            RAISE EXCEPTION 'Checkout history is immutable' USING ERRCODE = 'check_violation';
          END IF;
          old_core := OLD.details - 'cancellation_acceptance' - 'cancellation_waiver' - 'meeting_address';
          new_core := NEW.details - 'cancellation_acceptance' - 'cancellation_waiver' - 'meeting_address';
          IF old_core IS DISTINCT FROM new_core THEN
            RAISE EXCEPTION 'Checkout history is immutable' USING ERRCODE = 'check_violation';
          END IF;
          RETURN NEW;
        END;
        $$
    """)
    op.execute("DROP TRIGGER IF EXISTS checkout_quotes_immutable ON checkout_quotes")
    op.execute("""
        CREATE TRIGGER checkout_quotes_immutable
        BEFORE DELETE OR UPDATE ON checkout_quotes
        FOR EACH ROW EXECUTE FUNCTION allow_checkout_quote_policy_updates()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS checkout_quotes_immutable ON checkout_quotes")
    op.execute("""
        CREATE TRIGGER checkout_quotes_immutable
        BEFORE DELETE OR UPDATE ON checkout_quotes
        FOR EACH ROW EXECUTE FUNCTION reject_checkout_snapshot_mutation()
    """)
    op.execute("DROP FUNCTION IF EXISTS allow_checkout_quote_policy_updates()")
