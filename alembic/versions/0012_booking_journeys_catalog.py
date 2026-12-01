"""Reconcile booking journeys, vehicle catalog data and evaluator notifications."""

import csv
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import insert

revision = "0012_booking_journeys_catalog"
down_revision = "0011_vehicle_models"
branch_labels = None
depends_on = None

CATEGORIES = {
    "sedan": "Sedán", "suv": "SUV", "pickup": "Pickup", "hatchback": "Hatchback", "wagon": "Familiar",
    "minivan": "Miniván", "van": "Furgoneta", "coupe": "Deportivo", "utility": "Utilitario",
}


def ensure_booking_tracking() -> None:
    # Existing development databases may have applied these tables before the upstream revisions.
    op.create_table(
        "booking_journeys",
        sa.Column("booking_id", sa.Uuid(), sa.ForeignKey("bookings.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("latitude", sa.Float()),
        sa.Column("longitude", sa.Float()),
        sa.Column("received_at", sa.DateTime(timezone=True)),
        sa.Column("departed_at", sa.DateTime(timezone=True)),
        sa.Column("arrived_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("(latitude IS NULL) = (longitude IS NULL)", name="ck_journey_coordinate_pair"),
        sa.CheckConstraint(
            "latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180 AND received_at IS NOT NULL",
            name="ck_journey_coordinate_bounds",
        ),
        if_not_exists=True,
    )
    op.create_table(
        "evaluator_presence",
        sa.Column("evaluator_id", sa.Uuid(), sa.ForeignKey("evaluator_profiles.user_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("cell_latitude", sa.Float(), nullable=False),
        sa.Column("cell_longitude", sa.Float(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        if_not_exists=True,
    )
    op.create_index("ix_evaluator_presence_expires_at", "evaluator_presence", ["expires_at"], if_not_exists=True)


def seed_vehicle_catalog() -> None:
    categories = sa.table("vehicle_classes", sa.column("id", sa.Uuid()), sa.column("code", sa.String()),
                          sa.column("name", sa.String()), sa.column("active", sa.Boolean()))
    op.execute(insert(categories).values([
        {"id": uuid5(NAMESPACE_URL, f"chequeao:vehicle-class:{code}"), "code": code, "name": name, "active": True}
        for code, name in CATEGORIES.items()
    ]).on_conflict_do_nothing(index_elements=["code"]))

    models = sa.table("vehicle_models", sa.column("id", sa.Uuid()), sa.column("make", sa.String()),
                      sa.column("model", sa.String()), sa.column("category_code", sa.String()),
                      sa.column("priority", sa.Integer()), sa.column("search_text", sa.Text()))
    snapshot = Path(__file__).resolve().parent / "data" / "0011_vehicle_models.csv"
    with snapshot.open(encoding="utf-8", newline="") as source:
        batch = []
        for row in csv.DictReader(source):
            make, model = row["make"], row["model"]
            model_id = uuid5(NAMESPACE_URL, f"chequeao:vehicle-model:{make.casefold()}:{model.casefold()}")
            batch.append({"id": model_id, "make": make, "model": model, "category_code": row["category"],
                          "priority": int(row["priority"]), "search_text": row["search_text"]})
            if len(batch) == 400:
                op.execute(insert(models).values(batch).on_conflict_do_nothing())
                batch = []
        if batch:
            op.execute(insert(models).values(batch).on_conflict_do_nothing())


def upgrade() -> None:
    ensure_booking_tracking()
    seed_vehicle_catalog()
    # Some databases recorded the historical evaluator revision with only its tables.
    op.execute("""CREATE OR REPLACE FUNCTION evaluator_realtime_changed()
      RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN PERFORM pg_notify('evaluator_realtime', 'refresh'); RETURN NULL; END $$""")
    for table in ("checkout_offers", "checkouts", "evaluator_test_requests"):
        op.execute(f"""CREATE OR REPLACE TRIGGER evaluator_realtime_changed
          AFTER INSERT OR UPDATE OR DELETE ON {table}
          FOR EACH STATEMENT EXECUTE FUNCTION evaluator_realtime_changed()""")


def downgrade() -> None:
    # The data and notification triggers belong to tables from earlier revisions.
    op.drop_table("evaluator_presence")
    op.drop_table("booking_journeys")
