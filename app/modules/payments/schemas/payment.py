from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, computed_field

from app.modules.auth.schemas.authentication import Input

TestCardCode = Literal["sim_test_visa", "sim_test_mastercard"]


class AddTestCard(Input):
    id: TestCardCode


CustomerMovementKind = Literal["authorization", "capture", "release", "cancellation_fee", "refund", "tip", "tip_refund"]
PendingPaymentOperation = Literal["release", "cancellation_fee"]


class CustomerPaymentMovement(BaseModel):
    kind: CustomerMovementKind
    amount_minor: int
    created_at: datetime


class CustomerPaymentView(BaseModel):
    mode: Literal["simulated", "paypal_sandbox", "dlocal_go_sandbox"] = "simulated"
    reference: UUID
    status: Literal["authorized", "captured", "released", "refunded"]
    booking_id: UUID | None
    amount_minor: int
    captured_minor: int
    currency: str
    timezone: str
    method_brand: Literal["visa", "mastercard", "amex", "card", "paypal"] | None
    method_last4: str | None
    paypal_usd_minor: int | None = None
    pending_operation: PendingPaymentOperation | None = None
    movements: list[CustomerPaymentMovement]

    @property
    def charge(self) -> CustomerPaymentMovement | None:
        return next((m for m in self.movements if m.kind in {"capture", "cancellation_fee"} and m.amount_minor > 0), None)

    @computed_field
    @property
    def receipt_available(self) -> bool:
        return self.status in {"captured", "refunded"} and self.charge is not None
