"""Signed .pkpass files and the silent push that tells an iPhone to fetch the new one.

https://developer.apple.com/documentation/walletpasses
"""
import json
import ssl
from datetime import UTC, datetime
from functools import lru_cache
from hashlib import sha1
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.serialization import pkcs7

from app.core.config import get_settings

MIME = "application/vnd.apple.pkpass"
GONE = {"BadDeviceToken", "Unregistered", "DeviceTokenNotForTopic"}


def apple_ready() -> bool:
    settings = get_settings()
    return settings.wallet_ready and all((
        settings.apple_wallet_pass_type_id, settings.apple_wallet_team_id, settings.apple_wallet_certificate,
        settings.apple_wallet_private_key, settings.apple_wallet_wwdr_certificate,
    ))


def pem(value) -> bytes:
    return value.get_secret_value().replace("\\n", "\n").encode()


@lru_cache(maxsize=1)
def credentials():
    settings = get_settings()
    return (x509.load_pem_x509_certificate(pem(settings.apple_wallet_certificate)),
            serialization.load_pem_private_key(pem(settings.apple_wallet_private_key), password=None),
            x509.load_pem_x509_certificate(pem(settings.apple_wallet_wwdr_certificate)))


def package(document: dict, images: dict[str, bytes]) -> bytes:
    files = {"pass.json": json.dumps(document, ensure_ascii=False).encode(), **images}
    # Apple defines the manifest with SHA-1; what protects it is the signature, in SHA-256.
    manifest = json.dumps({name: sha1(data, usedforsecurity=False).hexdigest() for name, data in files.items()}).encode()
    certificate, key, intermediate = credentials()
    signature = (
        pkcs7.PKCS7SignatureBuilder().set_data(manifest).add_signer(certificate, key, hashes.SHA256())
        .add_certificate(intermediate)
        .sign(serialization.Encoding.DER, [pkcs7.PKCS7Options.DetachedSignature, pkcs7.PKCS7Options.Binary])
    )
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for name, data in {**files, "manifest.json": manifest, "signature": signature}.items():
            archive.writestr(name, data)
    return output.getvalue()


def push_context() -> ssl.SSLContext:
    """Wallet updates identify the sender with the certificate of the pass. ssl only reads it from a file."""
    settings = get_settings()
    context = ssl.create_default_context()
    with TemporaryDirectory() as folder:
        chain, key = Path(folder, "certificate.pem"), Path(folder, "key.pem")
        chain.write_bytes(pem(settings.apple_wallet_certificate))
        key.touch(mode=0o600)
        key.write_bytes(pem(settings.apple_wallet_private_key))
        context.load_cert_chain(chain, key)
    return context


async def notify(tokens: list[str]) -> set[str]:
    """Asks each iPhone to fetch its card again. Returns the tokens that no longer exist."""
    gone = set()
    async with httpx.AsyncClient(http2=True, verify=push_context(), timeout=10) as client:
        for token in tokens:
            response = await client.post(f"https://api.push.apple.com/3/device/{token}", json={}, headers={
                "apns-topic": get_settings().apple_wallet_pass_type_id, "apns-push-type": "background", "apns-priority": "5"})
            if response.is_success:
                continue
            try:
                reason = response.json().get("reason")
            except (ValueError, AttributeError):
                reason = None
            if response.status_code == 410 or reason in GONE:
                gone.add(token)
            else:
                response.raise_for_status()
    return gone


def http_date(value: datetime) -> str:
    from email.utils import format_datetime

    return format_datetime(value.astimezone(UTC).replace(microsecond=0), usegmt=True)
