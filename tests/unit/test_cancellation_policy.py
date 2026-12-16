from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException

from app.modules.checkout.schemas.checkout import CancellationPreview, CancellationTerms
from app.modules.checkout.services.cancellation import Evidence, require_confirmed_amount, stage_rate


AT = datetime(2026, 12, 16, 15, tzinfo=UTC)
PAST = AT - timedelta(minutes=10)
TERMS = CancellationTerms(cap_minor=60_000)


@pytest.mark.parametrize("evidence,scheduled,home,expected", [
    (Evidence(), False, True, ("searching", 0)),
    (Evidence(AT - timedelta(minutes=4, seconds=59), arrived_verified=True), False, True, ("grace", 0)),
    (Evidence(AT - timedelta(minutes=5)), False, True, ("assigned", 1000)),
    (Evidence(PAST, travel_verified=True), False, True, ("en_route", 2000)),
    (Evidence(PAST, travel_verified=True, arrived_verified=True), False, True, ("arrived", 3000)),
    (Evidence(PAST, work_recorded=True, arrived_verified=True), False, True, ("inspection_started", 5000)),
    (Evidence(PAST, submitted=True), False, True, ("completed", 0)),
    (Evidence(PAST, AT + timedelta(hours=2)), True, True, ("scheduled_free", 0)),
    (Evidence(PAST, AT + timedelta(hours=1)), True, True, ("late_reservation", 1000)),
    (Evidence(PAST, AT, travel_verified=True, arrived_verified=True), False, False, ("late_reservation", 1000)),
])
def test_cancellation_stage(evidence, scheduled, home, expected):
    assert stage_rate(TERMS, evidence, AT, scheduled=scheduled, home=home) == expected


@pytest.mark.parametrize("amount", [None, 0, 30_001])
def test_requires_customer_to_confirm_exact_charge(amount):
    with pytest.raises(HTTPException) as error:
        require_confirmed_amount(CancellationPreview(fee_minor=30_000, release_minor=170_000,
                                                     currency="DOP", stage="arrived"), amount)
    assert error.value.detail["code"] == "CANCELLATION_AMOUNT_CHANGED"
