"""Tokens of the cards, derived from the server secret.

A card is rebuilt each time its content changes, always with the same QR. Keeping only a hash, as the report links
do, would lose the token; deriving it means the database alone never opens a report.
"""
import hmac
from base64 import urlsafe_b64encode
from datetime import timedelta
from hashlib import sha256
from uuid import UUID

from app.core.config import get_settings
from app.core.security import now

DOWNLOAD_TTL = timedelta(minutes=10)


def derive(purpose: str, subject: object) -> str:
    key = get_settings().wallet_secret.get_secret_value().encode()
    return urlsafe_b64encode(hmac.new(key, f"wallet:{purpose}:{subject}".encode(), sha256).digest()[:24]).decode()


def qr_token(card_id: UUID) -> str:
    return derive("qr", card_id)


def apple_token(card_id: UUID) -> str:
    return derive("apple", card_id)


def same(supplied: str, expected: str) -> bool:
    return hmac.compare_digest(supplied.encode(), expected.encode())


def download_query(card_id: UUID) -> str:
    expires = int((now() + DOWNLOAD_TTL).timestamp())
    return f"expires={expires}&signature={derive('download', f'{card_id}:{expires}')}"


def valid_download(card_id: UUID, expires: int, signature: str) -> bool:
    return expires >= now().timestamp() and same(signature, derive("download", f"{card_id}:{expires}"))
