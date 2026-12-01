"""Publish vehicle catalog images from local files to the configured R2 bucket."""

import argparse
import io
from hashlib import sha256
from pathlib import Path

from PIL import Image, ImageOps
from sqlalchemy import create_engine, or_, select, text, update

from app.core.config import get_settings
from app.integrations.storage import client as storage
from app.modules.vehicles.models.vehicle import VehicleModel
from app.modules.vehicles.services.catalog_photos import CATEGORY_PHOTO_PREFIX, MODEL_PHOTO_PREFIX

MAX_SOURCE_BYTES = 16 * 1024 * 1024
MAX_PIXELS = 24_000_000


def prepare_photo(filename: str, prefix: str) -> tuple[str, bytes]:
    path = Path(filename)
    if path.stat().st_size > MAX_SOURCE_BYTES:
        raise ValueError(f"{path.name}: el archivo excede 16 MB.")
    with Image.open(path, formats=("PNG", "JPEG", "WEBP")) as image:
        if image.width * image.height > MAX_PIXELS or getattr(image, "is_animated", False):
            raise ValueError(f"{path.name}: la imagen es demasiado grande o está animada.")
        photo = ImageOps.exif_transpose(image).convert("RGBA")
        photo.thumbnail((720, 480), Image.Resampling.LANCZOS)
    output = io.BytesIO()
    photo.save(output, format="WEBP", quality=88, method=6)
    contents = output.getvalue()
    return f"{prefix}{sha256(contents).hexdigest()}.webp", contents


def publish(categories: dict[str, str], models: dict[tuple[str, str], str]) -> tuple[int, int]:
    assets: dict[str, bytes] = {}
    category_keys = {}
    model_keys = {}
    for code, filename in categories.items():
        key, contents = prepare_photo(filename, CATEGORY_PHOTO_PREFIX)
        assets[key] = contents
        category_keys[code] = key
    for name, filename in models.items():
        key, contents = prepare_photo(filename, MODEL_PHOTO_PREFIX)
        assets[key] = contents
        model_keys[name] = key

    engine = create_engine(get_settings().database_url, hide_parameters=True)
    try:
        with engine.begin() as db:
            for code in category_keys:
                if not db.scalar(select(VehicleModel.id).where(VehicleModel.category_code == code).limit(1)):
                    raise ValueError(f"No hay modelos en la categoría {code}.")
            model_ids = {}
            for make, model in model_keys:
                model_id = db.scalar(select(VehicleModel.id).where(VehicleModel.make == make, VehicleModel.model == model))
                if model_id is None:
                    raise ValueError(f"El catálogo no contiene {make} {model}.")
                model_ids[make, model] = model_id

            for key, contents in assets.items():
                storage.write_object(storage.project_prefix() + key, contents, "image/webp",
                                     cache_control="public, max-age=86400, immutable")

            db.execute(text("SELECT pg_advisory_xact_lock(616047168)"))
            changed = 0
            for name, key in sorted(model_keys.items()):
                result = db.execute(update(VehicleModel).where(
                    VehicleModel.id == model_ids[name], VehicleModel.photo_key.is_distinct_from(key),
                ).values(photo_key=key))
                changed += result.rowcount
            for code, key in sorted(category_keys.items()):
                result = db.execute(update(VehicleModel).where(
                    VehicleModel.category_code == code,
                    or_(VehicleModel.photo_key.is_(None), VehicleModel.photo_key.startswith(CATEGORY_PHOTO_PREFIX)),
                    VehicleModel.photo_key.is_distinct_from(key),
                ).values(photo_key=key))
                changed += result.rowcount
        return len(assets), changed
    finally:
        engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--category", nargs=2, metavar=("CODE", "FILE"), action="append", default=[])
    parser.add_argument("--model", nargs=3, metavar=("MAKE", "MODEL", "FILE"), action="append", default=[])
    args = parser.parse_args()
    if not (args.category or args.model):
        parser.error("Indica al menos una foto con --category o --model.")
    categories = dict(args.category)
    models = {(make, model): filename for make, model, filename in args.model}
    if len(categories) != len(args.category) or len(models) != len(args.model):
        parser.error("Cada categoría o modelo puede aparecer una sola vez.")
    try:
        assets, changed = publish(categories, models)
    except (ValueError, OSError, storage.StorageUnavailable) as error:
        parser.exit(1, f"{error}\n")
    print(f"Fotos publicadas en R2: {assets}. Filas actualizadas: {changed}.")


if __name__ == "__main__":
    main()
