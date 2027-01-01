"""Load asking prices from a CSV with the columns make, model, year, price, currency and date (YYYY-MM-DD)."""
import argparse
import asyncio
import csv
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_engine
from app.modules.rewards.models.reward import VehicleListing
from app.modules.vehicles.models.vehicle import VehicleModel


async def load(path: Path) -> tuple[int, list[str]]:
    engine, added, unknown = get_engine(), 0, []
    with path.open(encoding="utf-8-sig", newline="") as source:
        rows = list(csv.DictReader(source))
    try:
        async with AsyncSession(engine) as db, db.begin():
            models = {(make.casefold(), name.casefold()): key for key, make, name in await db.execute(
                select(VehicleModel.id, VehicleModel.make, VehicleModel.model))}
            for row in rows:
                model_id = models.get((row["make"].strip().casefold(), row["model"].strip().casefold()))
                if model_id is None:
                    unknown.append(f"{row['make']} {row['model']}")
                    continue
                observed = datetime.fromisoformat(row["date"]).replace(tzinfo=UTC)
                listing = {"vehicle_model_id": model_id, "year": int(row["year"]), "price_minor": round(float(row["price"]) * 100),
                           "currency": row.get("currency") or "DOP", "observed_at": observed}
                # Loading the same file twice does not count its prices twice.
                repeated = await db.scalar(select(func.count(VehicleListing.id)).where(
                    *(getattr(VehicleListing, key) == value for key, value in listing.items())))
                if not repeated:
                    db.add(VehicleListing(**listing))
                    await db.flush()
                    added += 1
    finally:
        await engine.dispose()
    return added, sorted(set(unknown))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    added, unknown = asyncio.run(load(parser.parse_args().file))
    print(f"{added} precios agregados.")
    if unknown:
        print("No están en el catálogo:", ", ".join(unknown))


if __name__ == "__main__":
    main()
