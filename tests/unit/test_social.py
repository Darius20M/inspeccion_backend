import asyncio
from datetime import timedelta
from types import SimpleNamespace

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from app.core.security import now
from app.modules.auth.services import social


@pytest.mark.parametrize("provider", ["google", "apple"])
def test_social_exchange_requires_signed_identity_and_bound_nonce(monkeypatch, provider):
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key(), as_dict=True)
    jwk["kid"] = "fixture-kid"
    team_key = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ).decode()
    settings = SimpleNamespace(
        social_callback_origin="https://api.example.com", social_web_return_url=None,
        google_client_id="test-client", google_client_secret=SimpleNamespace(get_secret_value=lambda: "provider-secret"),
        apple_client_id="test-client", apple_team_id="team-key", apple_key_id="kid",
        apple_private_key=SimpleNamespace(get_secret_value=lambda: team_key),
    )
    monkeypatch.setattr(social, "get_settings", lambda: settings)
    timestamp = now()
    claims = {
        "iss": social.ENDPOINTS[provider][3][0], "aud": "test-client", "sub": "verified-subject",
        "nonce": "expected-nonce", "iat": timestamp, "exp": timestamp + timedelta(minutes=5),
        "email": "customer@example.com", "email_verified": True,
    }
    issued = jwt.encode(claims, private, algorithm="RS256", headers={"kid": "fixture-kid"})
    previous_client = httpx.AsyncClient

    def respond(request):
        if request.method == "GET":
            return httpx.Response(200, json={"keys": [jwk]})
        if provider == "google":
            assert b"code_verifier=browser-proof" in request.content
        else:
            assert b"client_secret=ey" in request.content
        return httpx.Response(200, json={"id_token": issued})

    monkeypatch.setattr(social.httpx, "AsyncClient",
                        lambda **options: previous_client(transport=httpx.MockTransport(respond), **options))
    attempt = SimpleNamespace(target="mobile", verifier="browser-proof", nonce="expected-nonce")
    assert asyncio.run(social.exchange_identity(provider, attempt, "authorization-code", None))[:2] == (
        "verified-subject", "customer@example.com",
    )
    attempt.nonce = "other-flow"
    with pytest.raises(ValueError, match="Invalid nonce"):
        asyncio.run(social.exchange_identity(provider, attempt, "authorization-code", None))
