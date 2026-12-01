import re

from app.integrations.storage import client as storage

PHOTO_PREFIX = "vehicle-catalog/"
CATEGORY_PHOTO_PREFIX = PHOTO_PREFIX + "categories/"
MODEL_PHOTO_PREFIX = PHOTO_PREFIX + "models/"
PHOTO_PATH = "/vehicle-models/photos/"
PHOTO_TTL_SECONDS = 300
_photo_key = re.compile(r"vehicle-catalog/(?:categories|models)/[0-9a-f]{64}\.webp")


def photo_url(key: str | None) -> str | None:
    if key and _photo_key.fullmatch(key):
        return PHOTO_PATH + key.removeprefix(PHOTO_PREFIX)
    return None


def signed_photo_url(collection: str, filename: str) -> str | None:
    key = f"{PHOTO_PREFIX}{collection}/{filename}"
    if _photo_key.fullmatch(key):
        return storage.inline_image_url(storage.project_prefix() + key, PHOTO_TTL_SECONDS)
    return None
