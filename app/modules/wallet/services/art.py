"""The picture of each card, drawn as in the design: a yellow arc behind the vehicle or the portrait.

Sizes are in points of the design (358 wide) and drawn at three times their size before scaling down, so the
curves come out smooth. Apple wants a 375x144 strip and Google a 1032x336 banner.
"""
from base64 import b64decode
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from unicodedata import normalize

from PIL import Image, ImageDraw, ImageFont, ImageOps

from app.core.config import PROJECT_ROOT

ASSETS = PROJECT_ROOT / "app" / "assets" / "wallet"
INK, STRIP, YELLOW, GRAY, RING = "#111214", "#1D1E22", "#FFCC28", "#5A5D65", "#4A4D55"
DESIGN_WIDTH, DESIGN_HEIGHT = 358, 138
APPLE_SIZES = {"strip.png": (375, 144), "strip@2x.png": (750, 288), "strip@3x.png": (1125, 432)}
GOOGLE_SIZE = (1032, 336)
OVERSAMPLE = 2

# The same words as the illustrations of the app.
BODY_TYPES = {
    "sedan": "sedan", "suv": "suv", "utility": "suv", "utilitario": "suv", "jeepeta": "suv", "pickup": "pickup",
    "camioneta": "pickup", "minivan": "minivan", "van": "minivan", "furgoneta": "minivan", "hatchback": "hatchback",
    "wagon": "hatchback", "familiar": "hatchback", "coupe": "coupe", "deportivo": "coupe",
}


@dataclass(frozen=True)
class Art:
    kind: str  # vehicle, evaluator or company
    category: str | None = None
    picture: bytes | None = None
    initials: str = "C"
    retired: bool = False


@lru_cache
def asset(name: str) -> Image.Image:
    with Image.open(Path(ASSETS / name)) as image:
        return image.convert("RGBA")


def illustration(category: str | None) -> Image.Image:
    word = normalize("NFD", (category or "").strip().lower()).encode("ascii", "ignore").decode()
    return asset(f"vehicle-{BODY_TYPES.get(word, 'sedan')}.webp")


def cutout(picture: bytes | None) -> Image.Image | None:
    """The catalog photo, only if its background is transparent: a white box would break the card."""
    if not picture:
        return None
    try:
        with Image.open(BytesIO(picture), formats=["WEBP", "PNG"]) as image:
            if image.width * image.height > 20_000_000:
                return None
            result = image.convert("RGBA")
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    alpha = result.getchannel("A")
    corners = [(0, 0), (result.width - 1, 0), (0, result.height - 1), (result.width - 1, result.height - 1)]
    if any(alpha.getpixel(corner) > 8 for corner in corners):
        return None
    return result.crop(alpha.getbbox()) if alpha.getbbox() else None


def portrait(art: Art, size: int) -> Image.Image:
    """A round portrait, or the initials when there is no photo."""
    face = None
    if art.picture:
        try:
            with Image.open(BytesIO(art.picture), formats=["JPEG", "PNG", "WEBP"]) as image:
                upright = ImageOps.exif_transpose(image).convert("RGB")
            # Same crop as the design: a little closer, with the face above the center.
            zoomed = ImageOps.fit(upright, (round(size * 142 / 106),) * 2, Image.Resampling.LANCZOS, centering=(0.5, 0.35))
            left, top = round(zoomed.width * 18 / 142), round(zoomed.width * 3 / 142)
            face = zoomed.crop((left, top, left + size, top + size))
        except (OSError, ValueError, Image.DecompressionBombError):
            face = None
    if face is None:
        face = Image.new("RGB", (size, size), "#303139")
        ImageDraw.Draw(face).text((size / 2, size / 2), art.initials, font=ImageFont.load_default(size * .38), fill=YELLOW, anchor="mm")
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
    face.putalpha(mask)
    return face


def circle(draw: ImageDraw.ImageDraw, center: tuple[float, float], radius: float, scale: float, **options) -> None:
    x, y = center[0] * scale, center[1] * scale
    draw.ellipse((x - radius * scale, y - radius * scale, x + radius * scale, y + radius * scale), **options)


def compose(art: Art, size: tuple[int, int], *, banner: bool = False) -> Image.Image:
    width, height = size[0] * OVERSAMPLE, size[1] * OVERSAMPLE
    # A wider banner keeps the height of the design and gains room on the left.
    scale = height / DESIGN_HEIGHT if banner else max(width / DESIGN_WIDTH, height / DESIGN_HEIGHT)
    shift = width / scale - DESIGN_WIDTH
    centered = banner and art.kind == "evaluator"
    image = Image.new("RGBA", (width, height), YELLOW if centered and not art.retired else STRIP)
    lines = Image.new("RGBA", image.size)
    draw = ImageDraw.Draw(lines)
    stroke = max(1, round(1.5 * scale))
    middle = width / scale / 2
    if centered and not art.retired:
        for radius in (78, 104, 132, 162, 194):
            circle(draw, (middle, 69), radius, scale, outline=(17, 18, 20, 36), width=stroke)
    elif not centered:
        center = (304 + shift, 96)
        circle(draw, center, 114, scale, outline=RING if art.retired else (255, 204, 40, 89), width=stroke)
        circle(draw, center, 98, scale, fill=GRAY if art.retired else YELLOW)
    image = Image.alpha_composite(image, lines)

    if art.kind == "evaluator":
        left = middle - 57 if centered else 228 + shift
        ImageDraw.Draw(image).ellipse((left * scale, 12 * scale, (left + 114) * scale, 126 * scale), fill=INK)
        face = portrait(art, round(106 * scale))
        if art.retired:
            face = faded(face)
        image.alpha_composite(face, (round((left + 4) * scale), round(16 * scale)))
    else:
        if art.kind == "company":
            subject, box, right, bottom = asset("company.webp"), (176, 126), 2, 4
        else:
            subject, box, right, bottom = cutout(art.picture) or illustration(art.category), (186, 106), 4, 10
        subject = ImageOps.contain(subject, (round(box[0] * scale), round(box[1] * scale)), Image.Resampling.LANCZOS)
        if art.retired:
            subject = faded(subject)
        # Centered in its box, as object-fit: contain.
        x = width - (right + box[0]) * scale + (box[0] * scale - subject.width) / 2
        y = height - (bottom + box[1]) * scale + (box[1] * scale - subject.height) / 2
        image.alpha_composite(subject, (max(0, round(x)), max(0, round(y))))
    return image.convert("RGB").resize(size, Image.Resampling.LANCZOS)


def faded(image: Image.Image) -> Image.Image:
    gray = ImageOps.grayscale(image.convert("RGB")).point(lambda value: round(value * .8))
    result = gray.convert("RGBA")
    result.putalpha(image.getchannel("A"))
    return result


def png(image: Image.Image) -> bytes:
    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()


@lru_cache
def mark(size: int, *, circle_background: str = "#26272C") -> bytes:
    """The brand symbol on a dark square: the icon of the card and its logo in Google Wallet."""
    image = Image.new("RGBA", (size, size), circle_background)
    symbol = ImageOps.contain(asset("mark.png"), (round(size * .68), round(size * .68)), Image.Resampling.LANCZOS)
    image.alpha_composite(symbol, ((size - symbol.width) // 2, (size - symbol.height) // 2))
    return png(image.convert("RGB"))


@lru_cache
def wordmark(height: int) -> bytes:
    with Image.open(PROJECT_ROOT / "app" / "assets" / "brand" / "chequeao.png") as image:
        logo = image.convert("RGBA")
    return png(logo.resize((round(logo.width * height / logo.height), height), Image.Resampling.LANCZOS))


def decoded(photo: str | None) -> bytes | None:
    try:
        return b64decode(photo, validate=True) if photo else None
    except ValueError:
        return None
