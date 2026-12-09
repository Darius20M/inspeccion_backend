from typing import Literal

from app.modules.auth.schemas.authentication import Input

TestCardCode = Literal["sim_test_visa", "sim_test_mastercard"]


class AddTestCard(Input):
    id: TestCardCode
