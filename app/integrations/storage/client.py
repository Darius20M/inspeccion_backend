from functools import lru_cache
from urllib.parse import urlsplit
from uuid import UUID

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.core.config import get_settings


class StorageUnavailable(Exception):
    pass


class ObjectMissing(Exception):
    pass


class InvalidObjectSize(Exception):
    pass


def project_prefix() -> str:
    return f"inspeccion-vehicular/{get_settings().app_env}/"


def object_key(inspection_id: UUID, directory: str, filename: str) -> str:
    return f"{project_prefix()}inspections/{inspection_id}/{directory}/{filename}"


def scoped_key(key: str) -> str:
    if not key.startswith(project_prefix()) or any(part in {"", ".", ".."} for part in key.split("/")):
        raise ValueError("Object key is outside the inspection namespace")
    return key


@lru_cache
def storage_client():
    settings = get_settings()
    endpoint = urlsplit(settings.object_storage_endpoint or "")
    if (endpoint.scheme != "https" or not endpoint.hostname
            or not endpoint.hostname.endswith(".r2.cloudflarestorage.com") or endpoint.username or endpoint.password
            or endpoint.port is not None or endpoint.path not in ("", "/") or endpoint.query or endpoint.fragment
            or not settings.object_storage_bucket or not settings.object_storage_access_key
            or not settings.object_storage_secret_key):
        raise StorageUnavailable("R2 configuration is incomplete")
    return boto3.client(
        "s3", endpoint_url=endpoint.geturl(), region_name=settings.object_storage_region,
        aws_access_key_id=settings.object_storage_access_key.get_secret_value(),
        aws_secret_access_key=settings.object_storage_secret_key.get_secret_value(),
        config=Config(
            signature_version="s3v4", connect_timeout=4, read_timeout=6,
            retries={"total_max_attempts": 2}, s3={"addressing_style": "path"},
            request_checksum_calculation="when_required", response_checksum_validation="when_required",
        ),
    )


def upload_url(key: str, mime: str, size: int, expires_in: int) -> str:
    return storage_client().generate_presigned_url(
        "put_object", Params={"Bucket": get_settings().object_storage_bucket, "Key": scoped_key(key),
                              "ContentType": mime, "ContentLength": size},
        ExpiresIn=expires_in, HttpMethod="PUT",
    )


def download_url(key: str, filename: str, expires_in: int) -> str:
    return storage_client().generate_presigned_url(
        "get_object", Params={"Bucket": get_settings().object_storage_bucket, "Key": scoped_key(key),
                              "ResponseCacheControl": "private, no-store",
                              "ResponseContentDisposition": f'attachment; filename="{filename}"'},
        ExpiresIn=expires_in, HttpMethod="GET",
    )


def inline_image_url(key: str, expires_in: int) -> str:
    try:
        return storage_client().generate_presigned_url(
            "get_object",
            Params={"Bucket": get_settings().object_storage_bucket, "Key": scoped_key(key)},
            ExpiresIn=expires_in, HttpMethod="GET",
        )
    except (ClientError, BotoCoreError):
        raise StorageUnavailable("R2 image signing failed") from None


def read_image(key: str, limit: int = 5_000_000) -> bytes:
    """A picture of the catalog, whose size nobody wrote down."""
    try:
        result = storage_client().get_object(Bucket=get_settings().object_storage_bucket, Key=scoped_key(key))
        with result["Body"] as body:
            if result["ContentLength"] > limit:
                raise ObjectMissing
            return body.read(limit)
    except (ClientError, BotoCoreError):
        raise StorageUnavailable("R2 read failed") from None


def read_object(key: str, size: int) -> bytes:
    try:
        result = storage_client().get_object(Bucket=get_settings().object_storage_bucket, Key=scoped_key(key))
        with result["Body"] as body:
            if result["ContentLength"] != size:
                raise InvalidObjectSize
            contents = body.read(size + 1)
            if len(contents) != size:
                raise InvalidObjectSize
            return contents
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") in {"NoSuchKey", "404", "NotFound"}:
            raise ObjectMissing from None
        raise StorageUnavailable("R2 read failed") from None
    except BotoCoreError:
        raise StorageUnavailable("R2 read failed") from None


def write_object(key: str, contents: bytes, mime: str, *, cache_control: str = "private, no-store") -> None:
    try:
        storage_client().put_object(
            Bucket=get_settings().object_storage_bucket, Key=scoped_key(key),
            Body=contents, ContentLength=len(contents), ContentType=mime, CacheControl=cache_control,
        )
    except (ClientError, BotoCoreError):
        raise StorageUnavailable("R2 write failed") from None


def delete_object(key: str) -> None:
    try:
        storage_client().delete_object(Bucket=get_settings().object_storage_bucket, Key=scoped_key(key))
    except (ClientError, BotoCoreError):
        raise StorageUnavailable("R2 delete failed") from None
