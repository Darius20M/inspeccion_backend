import math
import re
import unicodedata
from datetime import datetime
from hashlib import sha256

from app.modules.vehicles.schemas.intelligence import (
    SuggestedVehicleCheck, VehicleDetails, VehicleFinding, VehicleIntelligence, VehicleRecall,
)

SYSTEMS = {
    "camera": {"backup camera", "rearview camera", "rear view camera", "camara de reversa",
               "camara trasera", "back over prevention sensing system camera"},
    "electrical": {"electrical system", "sistema electrico", "electrical"},
    "brakes": {"service brakes", "service brakes hydraulic", "brakes", "frenos", "sistema de frenos"},
    "engine": {"engine", "motor", "engine and engine cooling"},
    "collision": {"forward collision avoidance", "sistema anticolision frontal", "anticolision frontal"},
    "belts": {"seat belts", "cinturones de seguridad", "cinturones"},
    "steering": {"steering", "direccion"},
    "airbags": {"air bags", "airbags", "bolsas de aire"},
    "lights": {"exterior lighting", "iluminacion exterior", "luces exteriores"},
    "transmission": {"transmission", "transmision"},
    "tires": {"tires", "neumaticos", "llantas"},
}
SYSTEM_NAMES = {
    "camera": "Cámara de reversa", "electrical": "Sistema eléctrico", "brakes": "Frenos", "engine": "Motor",
    "collision": "Sistema anticolisión frontal", "belts": "Cinturones de seguridad", "steering": "Dirección",
    "airbags": "Bolsas de aire", "lights": "Iluminación exterior", "transmission": "Transmisión", "tires": "Neumáticos",
}


def normalized_name(value: str) -> str:
    ascii_value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower()
    return " ".join(re.findall(r"[a-z0-9]+", ascii_value))


def component_system(value: str) -> str | None:
    name = normalized_name(value)
    return next((key for key, aliases in SYSTEMS.items() if name in aliases), None)


def mapping(value) -> dict:
    return value if isinstance(value, dict) else {}


def rows(value, limit: int = 100):
    return [row for row in value[:limit] if isinstance(row, dict)] if isinstance(value, list) else []


def clean(value, size: int = 120) -> str | None:
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    if not value or value.casefold() in {"unknown", "not applicable", "not available", "n/a", "null", "none", "-", "nan"}:
        return None
    return value[:size]


def number(value, suffix: str = "") -> str | None:
    if type(value) not in (int, float) or not 0 < value <= 1_000_000 or not math.isfinite(value):
        return None
    return f"{value:g}{suffix}"


def facts(*entries: tuple[str, str | None]) -> list[dict]:
    return [{"label": label, "value": value} for label, value in entries if value]


def decode_details(vehicle: dict, engine: dict, transmission: dict, doubtful: set[str]) -> VehicleDetails:
    fuel = clean(engine.get("fuel_type"), 80)
    drive = clean(transmission.get("drive_type"), 80)
    return VehicleDetails(
        trim=clean(vehicle.get("trim"), 80), body=clean(vehicle.get("body_class"), 80),
        fuel={"Gasoline": "Gasolina", "Electric": "Eléctrico", "Diesel": "Diésel"}.get(fuel, fuel),
        engine=number(engine.get("displacement_l"), " L") if "engine.displacement_l" not in doubtful else None,
        transmission=clean(transmission.get("type"), 80) if "transmission.type" not in doubtful else None,
        drive=drive.split("/", 1)[0] if drive and "transmission.drive_type" not in doubtful else None,
    )


def factory_equipment(equipment: dict) -> list[dict]:
    labels = {
        "abs": "ABS", "esc": "Control de estabilidad", "traction_control": "Control de tracción",
        "airbags_front": "Airbags frontales", "airbags_side": "Airbags laterales", "airbags_curtain": "Airbags de cortina",
        "airbags_knee": "Airbags de rodilla", "seat_belt_type": "Cinturones", "pretensioner": "Pretensores de cinturón",
        "blind_spot": "Monitoreo de punto ciego", "lane_keeping": "Asistencia de carril",
        "forward_collision_warning": "Alerta de colisión frontal", "backup_camera": "Cámara de reversa",
        "auto_emergency_braking": "Frenado de emergencia automático", "adaptive_cruise": "Control crucero adaptativo",
        "lane_departure_warning": "Alerta de salida de carril", "pedestrian_detection": "Detección de peatones",
        "parking_assist": "Asistencia de estacionamiento", "daytime_running_lights": "Luces diurnas",
        "tpms": "Monitoreo de presión de neumáticos",
    }
    result = []
    for key, label in labels.items():
        value = clean(equipment.get(key))
        if not value or value.lower() in {"no", "not equipped", "not offered", "not available", "absent"}:
            continue
        meaning = {"standard": "De serie", "optional": "Opcional", "direct": "Directo", "indirect": "Indirecto"}
        result.append({"label": label, "value": meaning.get(value.lower(), value)})
    return result


def test_specs(payload: dict, year: int | None, decoded_seats: str | None) -> list[dict]:
    result = []
    tests = mapping(payload.get("test_vehicle_specs"))
    tire_data = mapping(payload.get("tire_placard"))
    for block in (tests, tire_data):
        matches = [row for row in rows(block.get("vehicles")) if year is not None and row.get("model_year") == year]
        for row in matches[:3]:
            tank, tires = mapping(row.get("fuel_tank")), mapping(row.get("tires"))
            reference = clean(row.get("tested_as")) or f"Vehículo de prueba NHTSA {year}"
            capacity = number(tank.get("litres"), " L")
            tank_value = capacity or number(tank.get("gallons"), " gal")
            for fact in facts(("Tanque", tank_value),
                              ("Carga útil", number(mapping(row.get("payload_vehicle_capacity_weight")).get("kg"), " kg")),
                              ("Pasajeros", None if decoded_seats else number(mapping(row.get("seating")).get("total"))),
                              ("Neumáticos delanteros", clean(tires.get("front"))),
                              ("Neumáticos traseros", clean(tires.get("rear")))):
                detail = {**fact, "reference": reference}
                if detail not in result:
                    result.append(detail)
    return result


def tire_reference(payload: dict, year: int | None) -> list[dict]:
    result = []
    block = mapping(payload.get("tire_placard"))
    matches = [row for row in rows(block.get("vehicles")) if year is not None and row.get("model_year") == year]
    for row in matches[:3]:
        tires, psi, kpa = (mapping(row.get(key)) for key in ("tires", "cold_pressure_psi", "cold_pressure_kpa"))
        variant = clean(row.get("tested_as")) or f"NHTSA {year}"
        trim = clean(row.get("vin_decoded_trim"))
        if trim and trim.casefold() not in variant.casefold():
            variant = f"{variant} · {trim}"
        for axle, label in (("front", "delanteros"), ("rear", "traseros")):
            pressure = " / ".join(filter(None, (number(psi.get(axle), " psi"), number(kpa.get(axle), " kPa"))))
            for fact in facts((f"Neumáticos {label}", clean(tires.get(axle))),
                              (f"Presión en frío · {label}", pressure)):
                entry = {**fact, "reference": variant}
                if entry not in result:
                    result.append(entry)
    return result


def consumption(fuel: dict) -> list[dict]:
    ranges = mapping(fuel.get("mpg_range"))
    unit = (clean(ranges.get("unit"), 8) or clean(fuel.get("unit"), 8) or "").lower()
    if unit not in ("mpg", "mpge"):
        unit = "mpg" if fuel.get("is_ev") is False else None
    if unit is None:
        return []
    configurations = fuel.get("configuration_count")
    multiple = (type(configurations) is int and configurations > 1) or len(rows(fuel.get("configurations"))) > 1
    result = []
    for key, label in (("city", "Ciudad"), ("highway", "Carretera"), ("combined", "Combinado")):
        interval = mapping(ranges.get(key))
        low, high = number(interval.get("min")), number(interval.get("max"))
        if low and high and interval["min"] <= interval["max"]:
            value = low if low == high else f"{low}–{high}"
        else:
            value = number(fuel.get(f"{key}_mpg")) if fuel.get("available") is True and not multiple else None
        if value:
            result.append({"label": label, "value": f"{value} {'MPGe' if unit == 'mpge' else 'MPG'}"})
    return result


def model_recalls(block: dict) -> list[dict]:
    unique = {}
    for row in rows(block.get("recalls")):
        code, name = clean(row.get("campaign_number"), 30), clean(row.get("component"), 200)
        if not code or not name or code in unique:
            continue
        system = component_system(name)
        date = clean(row.get("report_received_date")) or clean(row.get("report_date")) or ""
        match = re.search(r"\b(?:19|20)\d{2}\b", date)
        unique[code] = {
            "code": code, "component": SYSTEM_NAMES.get(system, name), "year": int(match[0]) if match else None,
            "summary": clean(row.get("summary"), 2400), "risk": clean(row.get("consequence"), 1600),
            "remedy": clean(row.get("remedy"), 1800), "superseded_by": clean(row.get("superseded_by"), 80),
            "system": system,
        }
    return list(unique.values())


def model_complaints(block: dict) -> list[dict]:
    result = []
    for row in rows(block.get("top_components")):
        name, count = clean(row.get("component")), row.get("count")
        if not name or "unknown" in name.lower() or type(count) is not int or not 0 < count <= 1_000_000:
            continue
        system = component_system(name)
        result.append({"component": SYSTEM_NAMES.get(system, name), "system": system, "count": count})
    return sorted(result, key=lambda row: -row["count"])[:8]


def reference_photo(block: dict, year: int | None) -> tuple[str | None, str | None]:
    for item in rows(block.get("items")):
        if item.get("phase") != "pre_test" or year is None or item.get("model_year") != year:
            continue
        value = clean(item.get("thumbnail_url"), 512)
        if value and re.fullmatch(r"https://mcp\.vin/nhtsa-photos/[0-9]+/[A-Za-z0-9_-]+\.webp", value):
            return value, clean(item.get("tested_as"))
    return None, None


def normalize_intelligence(payload: dict, vin: str, checked_at: datetime) -> VehicleIntelligence | None:
    if payload.get("valid") is not True or payload.get("vin") != vin:
        return None
    vehicle, engine, transmission = (mapping(payload.get(key)) for key in ("vehicle", "engine", "transmission"))
    make, model = clean(vehicle.get("make"), 60), clean(vehicle.get("model"), 60)
    if not make or not model:
        return None
    year = vehicle.get("year")
    year = year if type(year) is int and 1886 <= year <= checked_at.year + 1 else None
    checks = rows(mapping(payload.get("decode_checks")).get("fields"))
    doubtful = {row["decoded_field"] for row in checks
                if row.get("status") == "doubtful" and isinstance(row.get("decoded_field"), str)}
    details = decode_details(vehicle, engine, transmission, doubtful)
    plant, dimensions = (mapping(payload.get(key)) for key in ("plant", "dimensions"))
    seats = clean(mapping(payload.get("raw_nhtsa")).get("Seats"), 6)
    seats = seats if seats and re.fullmatch(r"[1-9][0-9]?", seats) and "raw_nhtsa.Seats" not in doubtful else None
    identity = facts(("Tipo de vehículo", clean(vehicle.get("vehicle_type"))), ("Carrocería", details.body),
                     ("País", clean(plant.get("country"))), ("Planta", clean(plant.get("company"))),
                     ("Localidad", ", ".join(filter(None, (clean(plant.get("city")), clean(plant.get("state")))))))
    specifications = facts(
        ("Cilindrada", details.engine), ("Motorización", clean(engine.get("type"))),
        ("Potencia", number(engine.get("hp"), " HP") if "engine.hp" not in doubtful else None),
        ("Cilindros", number(engine.get("cylinders")) if "engine.cylinders" not in doubtful else None),
        ("Combustible", details.fuel), ("Inyección", clean(engine.get("fuel_injection"))),
        ("Transmisión", details.transmission), ("Tracción", details.drive),
        ("Distancia entre ejes", number(dimensions.get("wheel_base"), " in")),
        ("Ancho de vía", number(dimensions.get("track_width"), " in")),
        ("Peso en vacío", number(dimensions.get("curb_weight"), " lb")),
        ("Peso bruto", clean(dimensions.get("gvwr")) if "dimensions.gvwr" not in doubtful else None),
        ("Pasajeros", seats),
    )
    if not details.transmission:
        for check in checks:
            if (
                check.get("decoded_field") == "transmission.type" and check.get("status") in ("filled", "corrected")
                and check.get("basis") == "nhtsa_test_vehicle_pattern" and (shown := clean(check.get("shown")))
            ):
                specifications.append({"label": "Transmisión", "value": shown, "reference": "Vehículo de prueba NHTSA"})
                break
    specifications.extend(test_specs(payload, year, seats))
    safety = mapping(payload.get("safety_ratings"))
    ratings = [{"label": label, "stars": safety[key]} for key, label in (
        ("overall", "General"), ("frontal_driver", "Frontal · conductor"), ("frontal_passenger", "Frontal · pasajero"),
        ("side_driver", "Lateral · conductor"), ("side_passenger", "Lateral · pasajero"),
        ("side_pole", "Impacto lateral contra poste"), ("rollover", "Vuelco"),
    ) if type(safety.get(key)) is int and 1 <= safety[key] <= 5]
    recalls = model_recalls(mapping(payload.get("recalls")))
    mileage = consumption(mapping(payload.get("fuel_economy")))
    photo_url, photo_reference = reference_photo(mapping(payload.get("photos")), year)
    checksum = mapping(mapping(payload.get("validation")).get("checksum")).get("valid")
    tires = tire_reference(payload, year)
    return VehicleIntelligence(
        vin=vin, checked_at=checked_at, make=make, model=model, year=year, details=details, identity=identity,
        specifications=specifications, factory_equipment=factory_equipment(mapping(payload.get("safety_equipment"))),
        ratings=ratings, rating_variant=clean(mapping(safety.get("variant_match")).get("description")),
        consumption=mileage, tire_reference=tires, checksum_valid=checksum if isinstance(checksum, bool) else None,
        recalls=recalls, recall_check_url=f"https://www.nhtsa.gov/recalls?vin={vin}" if recalls else None,
        complaints=model_complaints(mapping(payload.get("complaints"))),
        photo_url=photo_url, photo_reference=photo_reference, sources=["MCP.VIN", "NHTSA"] + (["EPA"] if mileage else []),
    )


def with_recommendations(data: VehicleIntelligence) -> VehicleIntelligence:
    items: dict[str, SuggestedVehicleCheck] = {}
    for source in [*data.recalls, *data.complaints]:
        component = source.component
        system = source.system or component_system(component)
        key = system or "ext_" + sha256(normalized_name(component).encode()).hexdigest()[:16]
        item = items.setdefault(key, SuggestedVehicleCheck(
            key=key, component=SYSTEM_NAMES.get(system, component), recall_codes=[],
        ))
        if isinstance(source, VehicleRecall):
            item.recall_codes.append(source.code)
        else:
            item.complaints = max(item.complaints or 0, source.count)
    ordered = sorted(items.values(), key=lambda item: (not item.recall_codes, -(item.complaints or 0)))
    return data.model_copy(update={"recommendations": ordered[:16]})


def related_findings(data: VehicleIntelligence, fields: list[dict], answers: dict) -> list[VehicleFinding]:
    # Match only explicit component names. A general notes field cannot verify a safety item.
    matches = {}
    severity = {"pass": 0, "unverified": 1, "fail": 2}
    for field in fields:
        if field["kind"] != "check":
            continue
        system = component_system(field["key"]) or component_system(field["label"])
        if system is None:
            continue
        recalls = [item.code for item in data.recalls if item.system == system]
        complaints = max((item.count for item in data.complaints if item.system == system), default=None)
        if not recalls and complaints is None:
            continue
        answer = mapping(answers.get(field["key"])).get("value")
        result = answer if answer in ("pass", "fail") else "unverified"
        previous = matches.get(system)
        if previous is None or severity[result] > severity[previous.result]:
            matches[system] = VehicleFinding(component=SYSTEM_NAMES[system], recall_codes=recalls,
                                             complaints=complaints, result=result)
    return list(matches.values())
