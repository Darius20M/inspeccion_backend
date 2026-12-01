"""Deterministic test adapter. Payment state is persisted by the domain service."""
from fastapi import HTTPException

from app.core.config import get_settings


def require_simulator() -> None:
    settings = get_settings()
    if settings.app_env == "prod" or not settings.payment_simulation_enabled:
        raise HTTPException(503, detail={"code": "PAYMENT_SIMULATION_DISABLED"})


def authorize(method: str) -> None:
    require_simulator()
    if method not in {"sim_approved", "sim_mastercard"}:
        raise HTTPException(402, detail={"code": "SIMULATED_PAYMENT_DECLINED"})
