from datetime import UTC, datetime, timedelta
from email import policy
from email.parser import BytesParser
from ipaddress import IPv4Address
import smtplib
import socket
import ssl

from aiosmtpd.controller import Controller
from aiosmtpd.smtp import AuthResult
from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from pydantic import SecretStr
import pytest

from app.core import security
from app.core.config import Settings
from app.integrations.email import client


@pytest.fixture
def smtp_tls(tmp_path, monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    timestamp = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(timestamp - timedelta(minutes=1))
        .not_valid_after(timestamp + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(IPv4Address("127.0.0.1"))]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "smtp-cert.pem"
    key_path = tmp_path / "smtp-key.pem"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ))
    monkeypatch.setenv("SSL_CERT_FILE", str(cert_path))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    return context


@pytest.mark.parametrize("transport", ["starttls", "ssl"])
def test_delivery_with_tls_and_authentication(smtp_tls, monkeypatch, transport):
    received = []
    credentials = (b"test-account", b"test-smtp-password")

    class Inbox:
        async def handle_DATA(self, server, session, envelope):
            received.append((session.authenticated, envelope))
            return "250 received"

    def authenticate(server, session, envelope, mechanism, auth_data):
        return AuthResult(success=(auth_data.login, auth_data.password) == credentials, handled=False)

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    tls = (
        {"tls_context": smtp_tls, "require_starttls": True, "auth_require_tls": True}
        if transport == "starttls"
        else {"ssl_context": smtp_tls, "auth_require_tls": False}
    )
    controller = Controller(Inbox(), hostname="127.0.0.1", port=port, authenticator=authenticate, **tls)
    settings = Settings(
        _env_file=None, app_env="dev", db_host="localhost", db_name="test", db_user="test", db_password="test",
        smtp_host=controller.hostname, smtp_port=port, smtp_security=transport, smtp_from="sender@example.com",
        smtp_user=credentials[0].decode(), smtp_password=credentials[1].decode(),
        mail_encryption_key=Fernet.generate_key().decode(),
    )
    monkeypatch.setattr(client, "get_settings", lambda: settings)
    monkeypatch.setattr(security, "get_settings", lambda: settings)
    controller.start()
    try:
        client.deliver("recipient@example.com", "SMTP de prueba", "Mensaje de prueba.")

        settings = settings.model_copy(update={"smtp_password": SecretStr("invalid-password")})
        with pytest.raises(smtplib.SMTPAuthenticationError):
            client.deliver("recipient@example.com", "SMTP de prueba", "No debe entregarse.")
    finally:
        controller.stop()

    [(authenticated, envelope)] = received
    assert authenticated
    assert envelope.rcpt_tos == ["recipient@example.com"]
    message = BytesParser(policy=policy.default).parsebytes(envelope.original_content)
    assert message["From"] == "sender@example.com"
    assert message["Subject"] == "SMTP de prueba"
    assert message.get_content().strip() == "Mensaje de prueba."
