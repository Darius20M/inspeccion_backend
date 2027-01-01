import pytest

from app.modules.customers.schemas.customer import valid_tax_id


@pytest.mark.parametrize("value", ["131246796", "101010632", "00113918205"])
def test_real_check_digits(value):
    assert valid_tax_id(value)


@pytest.mark.parametrize("value", ["131246795", "000", "00113918206", "1312467961"])
def test_wrong_numbers(value):
    assert not valid_tax_id(value)
