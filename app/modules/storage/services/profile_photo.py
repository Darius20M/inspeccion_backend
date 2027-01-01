from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from io import BytesIO

from fastapi import HTTPException
from PIL import Image, ImageOps

MAX_PROFILE_PHOTO_LENGTH = 1_000_000


def sanitize_image(source: str, error_code: str, *, size: int) -> bytes:
    """A clean JPEG without the metadata of the original, whatever was uploaded."""
    try:
        raw = b64decode(source, validate=True)
        with Image.open(BytesIO(raw), formats=["JPEG", "PNG", "WEBP"]) as image:
            if image.width * image.height > 40_000_000:
                raise ValueError("Image too large")
            picture = ImageOps.exif_transpose(image)
            picture.thumbnail((size, size))
            if picture.mode in ("RGBA", "LA", "P"):
                picture = picture.convert("RGBA")
                # A transparent logo would turn black in a JPEG.
                page = Image.new("RGBA", picture.size, "#FFFFFF")
                picture = Image.alpha_composite(page, picture)
            output = BytesIO()
            picture.convert("RGB").save(output, format="JPEG", quality=82)
        return output.getvalue()
    except (Base64Error, OSError, ValueError, Image.DecompressionBombError):
        raise HTTPException(422, detail={"code": error_code}) from None


def sanitize_profile_photo(source: str, error_code: str, *, size: int = 512) -> str:
    try:
        raw = b64decode(source, validate=True)
        with Image.open(BytesIO(raw), formats=["JPEG", "PNG", "WEBP"]) as image:
            if image.width * image.height > 20_000_000:
                raise ValueError("Image too large")
            portrait = ImageOps.exif_transpose(image)
            portrait.thumbnail((size, size))
            output = BytesIO()
            portrait.convert("RGB").save(output, format="JPEG", quality=80)
        return b64encode(output.getvalue()).decode("ascii")
    except (Base64Error, OSError, ValueError, Image.DecompressionBombError):
        raise HTTPException(422, detail={"code": error_code}) from None
