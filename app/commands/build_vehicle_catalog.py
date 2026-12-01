"""Build the bundled vehicle catalog from the FuelEconomy.gov vehicles.csv.zip."""
import argparse
import csv
import io
import re
import unicodedata
from collections import defaultdict
from pathlib import Path
from zipfile import ZipFile

# Market-specific models confirmed by local distributors or catalogues.
DOMINICAN_MODELS = (
    ("Toyota", "Hilux", "pickup"), ("Toyota", "Yaris Cross", "suv"), ("Toyota", "Raize", "suv"),
    ("Toyota", "Hiace", "van"), ("Toyota", "Fortuner", "suv"), ("Toyota", "Land Cruiser Prado", "suv"),
    ("Toyota", "Alphard", "minivan"), ("Mitsubishi", "L200", "pickup"), ("Suzuki", "Jimny", "suv"),
)
FEATURED = (
    ("Mazda", "CX-9"), ("Mazda", "CX-3"), ("Toyota", "Corolla"), ("Toyota", "RAV4"),
    ("Honda", "Civic"), ("Honda", "CR-V"), ("Hyundai", "Tucson"), ("Kia", "Sportage"),
    ("Toyota", "Hilux"), ("Hyundai", "Elantra"), ("Toyota", "Yaris Cross"), ("Mazda", "CX-5"),
)
HATCHBACKS = {
    "Chevrolet": ("Bolt EV", "Spark", "Sonic Hatchback"),
    "Ford": ("Fiesta Hatchback", "Focus Hatchback"),
    "Honda": ("Fit", "Fit EV", "Civic Hatchback", "Civic 5Dr"),
    "Hyundai": ("Veloster", "Veloster N", "Accent Hatchback", "IONIQ Electric", "Ioniq"),
    "Kia": ("Soul", "Soul Electric", "Rio 5", "Rio Hatchback"),
    "Mazda": ("3 5-Door", "3 Hatchback", "Mazda3 5-Door", "Mazda3 Hatchback", "Mazda2"),
    "MINI": ("Cooper Hardtop", "Cooper S Hardtop"),
    "Nissan": ("Leaf", "Versa Note"),
    "Toyota": ("Prius", "GR Corolla", "Yaris Hatchback", "Corolla iM", "Corolla Hatchback"),
    "Volkswagen": ("Golf", "Golf GTI", "Golf R"),
}
COUPES = {
    "Chevrolet": ("Camaro", "Corvette"), "Dodge": ("Challenger", "Viper"), "Ford": ("Mustang",),
    "Mazda": ("MX-5 Miata", "RX-7", "RX-8"), "Nissan": ("370Z", "350Z", "GT-R"),
    "Porsche": ("911", "Boxster", "Cayman"), "Toyota": ("GR86", "86", "Supra", "GR Supra"),
}
NOISE = re.compile(r"(?i)(?:[ /-](?:2wd|4wd|awd|fwd|rwd|4x[24]|2x4|2-wheel drive|4-wheel drive))\b")
DRIVE_MODE = re.compile(r"\s+\([^)]*(?:mode|transmission)[^)]*\)\s*$", re.IGNORECASE)


def search_text(value: str) -> str:
    ascii_value = unicodedata.normalize("NFKD", value).encode("ascii", errors="ignore").decode("ascii")
    return " ".join(re.findall(r"[a-z0-9]+", ascii_value.lower()))


def model_category(make: str, model: str, size_class: str) -> str:
    name, size = model.casefold(), size_class.casefold()
    if (make == "Mazda" and name.startswith("cx-")) or (make, model) in {
        ("Toyota", "RAV4"), ("Honda", "CR-V"), ("Kia", "Sportage"), ("Hyundai", "Kona"),
    }:
        return "suv"
    if "sport utility vehicle" in size:
        return "suv"
    if "pickup truck" in size:
        return "pickup"
    if "minivan" in size:
        return "minivan"
    if size.startswith("vans"):
        return "van"
    if "special purpose" in size:
        return "utility"
    if re.search(r"\b(hatchback|5[- ]door|5dr)\b", name) or any(name == item.casefold() for item in HATCHBACKS.get(make, ())):
        return "hatchback"
    if "station wagon" in size or " wagon" in name:
        return "wagon"
    if size == "two seaters" or re.search(r"\b(coupe|coupé|convertible|cabriolet|roadster|spyder)\b", name):
        return "coupe"
    if any(name == item.casefold() for item in COUPES.get(make, ())):
        return "coupe"
    return "sedan"


def catalogue_rows(rows):
    names = {}
    variants = defaultdict(lambda: defaultdict(set))
    for row in rows:
        make = " ".join(row["make"].split())
        model = " ".join(DRIVE_MODE.sub("", NOISE.sub("", row["model"])).strip(" /-").split())
        if not make or not model or not row["VClass"]:
            continue
        category = model_category(make, model, row["VClass"])
        key = (search_text(make), search_text(model))
        names.setdefault(key, (make, model))
        variants[key][category].add(int(row["year"]))
    unique = {}
    for key, options in variants.items():
        category = max(options, key=lambda item: (item != "utility", len(options[item]), max(options[item]), item))
        unique[key] = (*names[key], category)
    for make, model, category in DOMINICAN_MODELS:
        unique[(search_text(make), search_text(model))] = (make, model, category)
    priority = {pair: index for index, pair in enumerate(FEATURED)}
    sorted_models = sorted(unique.values(), key=lambda item: (priority.get(item[:2], 100), item))
    return [(make, model, category, priority.get((make, model), 100)) for make, model, category in sorted_models]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    with ZipFile(args.archive) as archive, archive.open("vehicles.csv") as source:
        rows = catalogue_rows(csv.DictReader(io.TextIOWrapper(source, encoding="utf-8-sig")))
    args.destination.parent.mkdir(parents=True, exist_ok=True)
    with args.destination.open("w", encoding="utf-8", newline="") as target:
        writer = csv.writer(target, lineterminator="\n")
        writer.writerow(("make", "model", "category", "priority", "search_text"))
        for make, model, category, priority in rows:
            normalized = search_text(make + " " + model)
            writer.writerow((make, model, category, priority, normalized + " " + normalized.replace(" ", "")))
    print(f"{len(rows)} model entries from {len({row[0] for row in rows})} brands")


if __name__ == "__main__":
    main()
