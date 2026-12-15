"""Deterministic test adapter. Payment state is persisted by the domain service."""
from fastapi import HTTPException

from app.core.config import get_settings


def available(*, timing: str | None = None) -> bool:
    settings = get_settings()
    return (settings.app_env != "prod" and settings.payment_simulation_enabled
            and (timing != "now" or settings.payment_simulation_immediate_enabled)
            and (timing != "scheduled" or not settings.scheduled_hosted_payment_enabled))


def require_simulator(*, timing: str | None = None) -> None:
    if not available(timing=timing):
        raise HTTPException(503, detail={"code": "PAYMENT_SIMULATION_DISABLED"})


def authorize(method: str) -> None:
    require_simulator()
    if method not in {"sim_approved", "sim_mastercard"}:
        raise HTTPException(402, detail={"code": "SIMULATED_PAYMENT_DECLINED"})
