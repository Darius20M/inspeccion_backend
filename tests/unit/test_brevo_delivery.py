import json

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException

from app.core import security
from app.core.config import Settings
from app.integrations.email import brevo, client


@pytest.fixture
def settings(monkeypatch):
    settings = Settings(
        _env_file=None, app_env="dev", db_host="localhost", db_name="test", db_user="test", db_password="test",
        email_transport="brevo", brevo_api_key="test-key", brevo_sender_email="sender@example.com",
        mail_encryption_key=Fernet.generate_key().decode(),
    )
    monkeypatch.setattr(client, "get_settings", lambda: settings)
    monkeypatch.setattr(security, "get_settings", lambda: settings)
    return settings


@pytest.mark.parametrize("provider_status", [201, 429])
def test_brevo_sends_a_transactional_message(settings, monkeypatch, provider_status):
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(provider_status)

    with httpx.Client(transport=httpx.MockTransport(handle)) as http_client:
        monkeypatch.setattr(brevo.httpx, "post", http_client.post)
        if provider_status == 201:
            client.deliver("recipient@example.com", "Verificación", "Tu código es 123456.")
        else:
            with pytest.raises(httpx.HTTPStatusError):
                client.deliver("recipient@example.com", "Verificación", "Tu código es 123456.")

    [request] = requests
    assert str(request.url) == "https://api.brevo.com/v3/smtp/email"
    assert request.headers["api-key"] == "test-key"
    assert json.loads(request.content) == {
        "sender": {"email": "sender@example.com", "name": "CHEQUEALO"},
        "to": [{"email": "recipient@example.com"}],
        "subject": "Verificación",
        "textContent": "Tu código es 123456.",
    }


@pytest.mark.parametrize("missing_setting", ["brevo_api_key", "brevo_sender_email"])
def test_brevo_requires_credentials_before_registration(settings, missing_setting):
    setattr(settings, missing_setting, None)
    with pytest.raises(HTTPException) as error:
        client.validate_delivery_settings()
    assert error.value.status_code == 503
    assert error.value.detail == {"code": "EMAIL_NOT_CONFIGURED"}
