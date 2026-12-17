from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.modules.inspections.schemas.inspection import ChecklistField
from app.modules.inspections.twin import mapped, model_key, progress


def test_v1_mapping_and_expiring_private_progress():
    keys = """tren_delantero tren_trasero rodamientos bolsas_de_aire motor transmision interior
              diferencial_4x4_abs aire_acondicionado luces catalizador compresion_motor amortiguadores
              suspension soporte_transmision soporte_motor evaporador radiador cremallera ventanas""".split()
    fields = [{"key": key} for key in keys]
    now = datetime.now(timezone.utc)
    inspection = SimpleNamespace(progress_at=now, answers={k: {"note": "private"} for k in keys}, revision=8,
                                 live_field="motor", twin_model=None, vehicle_class_name="SUV")
    view = progress(inspection, fields)
    assert view["total"] == view["recorded"] == 20
    assert view["active_system"] == "engine" and view["model_key"] == "suv-v1"
    assert "private" not in str(view)
    assert {g["key"]: g["total"] for g in view["systems"]} == {
        "steering": 6, "engine": 5, "safety": 2, "general": 1, "transmission": 2, "interior": 3, "body": 1,
    }
    assert mapped(fields[7])["zones"] == ["transmission", "safety"]
    assert mapped({"key": "mystery"})["system"] == "general"
    inspection.progress_at = now - timedelta(minutes=6)
    assert progress(inspection, fields)["active_system"] is None


def test_v1_models_and_template_validation():
    for name in ["Sedán", "SUV", "hatchback", "pickup", "minivan"]:
        assert model_key(name).endswith("-v1")
    assert model_key(None, "unknown") is None
    for zones in [["safety", "safety"], ["bad_zone"], []]:
        with pytest.raises(ValidationError):
            ChecklistField(key="motor", label="Motor", kind="check", zones=zones)
