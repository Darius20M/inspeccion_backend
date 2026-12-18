"""Immutable V1 mapping for legacy templates. New templates persist their mapping."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Literal
from unicodedata import normalize

SEDAN_PARTS = json.loads(Path(__file__).with_name("sedan_s4_parts.json").read_text(encoding="utf-8"))


def part_matches(model: str | None, field: dict, part: str) -> bool:
    definition = SEDAN_PARTS.get(part) if model == "sedan-v1" else None
    return bool(definition and definition["zone"] in mapped(field)["zones"])

System = Literal["engine", "steering", "transmission", "interior", "safety", "electrical", "body", "general"]
SYSTEM_KEYS = {
    "engine": "engine motor catalizador compresion_motor soporte_motor radiador aceite motor_compresion escape refrigerante",
    "steering": "steering direccion tren_delantero tren_trasero rodamientos amortiguadores suspension cremallera neumaticos",
    "safety": "safety brakes frenos airbags bolsas_de_aire cinturones luces abs",
    "interior": "interior aire_acondicionado evaporador asientos",
    "electrical": "electricidad sistema_electrico bateria alternador electrical",
    "transmission": "transmission transmision soporte_transmision diferencial caja_de_cambios",
    "body": "body carroceria chasis pintura ventanas estructura",
}
V1 = {k: group for group, keys in SYSTEM_KEYS.items() for k in keys.split()}


def mapped(field):
    system = field.get("system") or V1.get(field["key"], "general")
    zones = field.get("zones") or (["transmission", "safety"] if field["key"] == "diferencial_4x4_abs"
                                   and not field.get("system") else [system])
    return {**field, "system": system, "zones": zones}


def model_key(*values):
    for value in values:
        if not value:
            continue
        key = normalize("NFD", value.lower()).encode("ascii", "ignore").decode().strip()
        key = {"utilitario": "suv", "sport utility vehicle": "suv", "pick-up": "pickup",
               "pick up": "pickup", "camioneta": "pickup", "mini van": "minivan"}.get(key, key)
        if key in ("suv", "sedan", "pickup", "hatchback", "minivan"):
            return key + "-v1"
    return None


def progress(inspection, fields):
    groups = {}
    active = None
    for item in fields:
        field = mapped(item)
        key = field["system"]
        group = groups.setdefault(key, {"key": key, "total": 0, "recorded": 0, "zones": []})
        group["total"] += 1
        group["recorded"] += int(field["key"] in inspection.answers)
        for zone in field["zones"]:
            if zone not in group["zones"]:
                group["zones"].append(zone)
        if (field["key"] == inspection.live_field and inspection.progress_at
                and inspection.progress_at >= datetime.now(timezone.utc) - timedelta(minutes=5)):
            active = key
    return dict(recorded=sum(g["recorded"] for g in groups.values()), total=len(fields),
                revision=inspection.revision, updated_at=inspection.progress_at or inspection.started_at,
                model_key=inspection.twin_model or model_key(inspection.vehicle_class_name),
                systems=list(groups.values()), active_system=active, mapping_version=1)
