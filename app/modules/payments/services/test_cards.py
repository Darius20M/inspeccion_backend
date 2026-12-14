from dataclasses import dataclass
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.integrations.payments.client import require_simulator
from app.modules.payments.models.payment import CustomerTestCard
from app.modules.payments.schemas.payment import TestCardCode


@dataclass(frozen=True)
class TestCard:
    brand: str
    label: str
    number: str
    simulator_id: str

    def view(self, card_id: str) -> dict:
        return {"id": card_id, "label": self.label, "brand": self.brand, "last4": self.number[-4:], "live": False}


TEST_CARDS = {
    "sim_test_visa": TestCard("visa", "Visa", "4111111111111111", "sim_approved"),
    "sim_test_mastercard": TestCard("mastercard", "Mastercard", "5105105105105100", "sim_mastercard"),
}
BUILT_IN_METHODS = (
    {"id": "sim_approved", "label": "Visa", "brand": "visa", "last4": "4242", "live": False},
    {"id": "sim_mastercard", "label": "Mastercard", "brand": "mastercard", "last4": "4444", "live": False},
)


def simulated_method_display(method: str) -> tuple[str | None, str | None]:
    fixture = TEST_CARDS.get(method)
    if fixture is not None:
        return fixture.brand, fixture.number[-4:]
    built_in = next((card for card in BUILT_IN_METHODS if card["id"] == method), None)
    return (built_in["brand"], built_in["last4"]) if built_in else (None, None)


def test_card_catalog() -> list[dict]:
    require_simulator()
    return [{**card.view(card_id), "number": card.number} for card_id, card in TEST_CARDS.items()]


async def list_methods(db: AsyncSession, customer_id: UUID) -> list[dict]:
    settings = get_settings()
    if settings.app_env == "prod" or not settings.payment_simulation_enabled:
        return []
    codes = set(await db.scalars(select(CustomerTestCard.card_code).where(CustomerTestCard.customer_id == customer_id)))
    return [*BUILT_IN_METHODS, *(card.view(card_id) for card_id, card in TEST_CARDS.items() if card_id in codes)]


async def save_test_card(db: AsyncSession, customer_id: UUID, card_id: TestCardCode) -> dict:
    require_simulator()
    await db.execute(insert(CustomerTestCard).values(customer_id=customer_id, card_code=card_id).on_conflict_do_nothing())
    return TEST_CARDS[card_id].view(card_id)


async def resolve_simulator_method(db: AsyncSession, customer_id: UUID, method: str) -> str:
    fixture = TEST_CARDS.get(method)
    if fixture is None:
        return method
    require_simulator()
    if await db.get(CustomerTestCard, (customer_id, method)) is None:
        raise HTTPException(404, detail={"code": "PAYMENT_METHOD_NOT_FOUND"})
    return fixture.simulator_id
