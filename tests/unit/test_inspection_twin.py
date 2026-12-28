import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.modules.inspections.schemas.inspection import Answer, ChecklistField, DraftUpdate
from app.modules.inspections.services import inspection as service
from app.modules.inspections.twin import mapped, model_key, part_matches, progress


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


def test_linking_s4_parts_requires_the_matching_model_and_zone():
    assert part_matches("sedan-v1", {"key": "frenos"}, "disco_del_izq")
    assert part_matches("sedan-v1", {"key": "diferencial_4x4_abs"}, "caja")
    assert not part_matches("sedan-v1", {"key": "motor"}, "disco_del_izq")
    assert not part_matches("suv-v1", {"key": "frenos"}, "disco_del_izq")
    assert not part_matches("sedan-v1", {"key": "frenos"}, "pieza_inexistente")
    assert Answer(value="fail", part_id="disco_del_izq").model_dump()["part_id"] == "disco_del_izq"
    cleared = Answer(value="fail", part_id=None)
    assert "part_id" in cleared.model_fields_set and "part_id" not in cleared.model_dump()


def test_draft_saves_and_clears_a_part_link_without_inventing_a_piece(monkeypatch):
    async def exercise():
        row = SimpleNamespace(id=uuid4(), booking_id=uuid4(), template_id=uuid4(), answers={}, status="draft",
                              revision=1, twin_model="sedan-v1", vehicle_class_name="Sedán", vin=None)
        access = SimpleNamespace(inspection=row, record=SimpleNamespace(
            block=SimpleNamespace(status="in_progress"), quote=SimpleNamespace(customer_id=uuid4())))
        db = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(fields=[{"key": "frenos", "kind": "check"}])))
        actor = uuid4()

        async def save(**answer):
            return await service.save_draft(db, access, DraftUpdate(
                revision=row.revision, answers={"frenos": Answer(value="fail", **answer)},
            ), actor)

        await save(part_id="disco_del_izq")
        assert row.answers["frenos"]["part_id"] == "disco_del_izq"
        await save(note="Desgaste confirmado")
        assert row.answers["frenos"]["part_id"] == "disco_del_izq"
        with pytest.raises(HTTPException, match="INSPECTION_PART_INVALID"):
            await save(part_id="bateria")
        await save(part_id=None)
        assert "part_id" not in row.answers["frenos"]

    monkeypatch.setattr(service, "notify_progress", AsyncMock())
    monkeypatch.setattr(service, "journey_push", AsyncMock())
    monkeypatch.setattr(service, "audit", lambda *args: None)
    asyncio.run(exercise())
