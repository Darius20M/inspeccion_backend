import asyncio

from sqlalchemy.exc import IntegrityError

from app.main import database_error


def test_driver_details_and_bound_values_are_omitted(caplog):
    sensitive_value = "private-binding@example.com"
    error = IntegrityError("INSERT INTO users VALUES (:email)", {"email": sensitive_value},
                           ValueError(f"Duplicate value: {sensitive_value}"))
    response = asyncio.run(database_error(None, error))
    assert response.status_code == 500
    assert response.body == b'{"code":"DATABASE_ERROR"}'
    assert "IntegrityError" in caplog.text
    assert sensitive_value not in caplog.text
