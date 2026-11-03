"""Cloudflare R2 (S3-compatible) object storage for avatar images.

Image bytes never pass through the backend: clients PUT them straight to R2 with a
presigned URL, and the backend only signs, inspects, copies and deletes objects.
"""
import logging
import boto3
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError
from db.config import (
    get_avatar_public_base_url,
    get_r2_access_key_id,
    get_r2_account_id,
    get_r2_bucket,
    get_r2_secret_access_key,
)

logger = logging.getLogger(__name__)

# Every stored object gets a fresh key, so it never changes and can be cached forever.
CACHE_CONTROL = "public, max-age=31536000, immutable"


class StorageNotConfiguredError(Exception):
    pass


class StorageError(Exception):
    pass


_client = None
_client_settings: tuple | None = None


def _settings() -> tuple | None:
    settings = (
        get_r2_account_id(),
        get_r2_access_key_id(),
        get_r2_secret_access_key(),
        get_r2_bucket(),
        get_avatar_public_base_url(),
    )
    return settings if all(settings) else None


def is_configured() -> bool:
    return _settings() is not None


def _client_and_bucket():
    global _client, _client_settings
    settings = _settings()
    if settings is None:
        raise StorageNotConfiguredError("Avatar uploads are not configured")
    if _client is None or _client_settings != settings:
        account_id, access_key_id, secret_access_key, _, _ = settings
        _client = boto3.client(
            "s3",
            endpoint_url=f"https://{account_id}.r2.cloudflarestorage.com",
            aws_access_key_id=access_key_id,
            aws_secret_access_key=secret_access_key,
            region_name="auto",
            config=Config(signature_version="s3v4"),
        )
        _client_settings = settings
    return _client, settings[3]


def presign_put(key: str, content_type: str, size: int, expires_in: int) -> str:
    """A URL that accepts exactly one PUT of `size` bytes with this Content-Type: both are signed."""
    client, bucket = _client_and_bucket()
    try:
        return client.generate_presigned_url(
            "put_object",
            Params={"Bucket": bucket, "Key": key, "ContentType": content_type, "ContentLength": size},
            ExpiresIn=expires_in,
            HttpMethod="PUT",
        )
    except (BotoCoreError, ClientError) as e:
        raise StorageError("Could not create an upload URL") from e


def head(key: str) -> dict | None:
    """`{"size", "content_type"}` of the object, or None if it doesn't exist."""
    client, bucket = _client_and_bucket()
    try:
        response = client.head_object(Bucket=bucket, Key=key)
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
            return None
        raise StorageError("Could not read the uploaded file") from e
    except BotoCoreError as e:
        raise StorageError("Could not read the uploaded file") from e
    return {"size": response["ContentLength"], "content_type": response.get("ContentType")}


def copy(source_key: str, dest_key: str, content_type: str) -> None:
    client, bucket = _client_and_bucket()
    try:
        client.copy_object(
            Bucket=bucket,
            Key=dest_key,
            CopySource={"Bucket": bucket, "Key": source_key},
            MetadataDirective="REPLACE",
            ContentType=content_type,
            CacheControl=CACHE_CONTROL,
        )
    except (BotoCoreError, ClientError) as e:
        raise StorageError("Could not save the uploaded file") from e


def delete(key: str) -> None:
    """Best-effort: logs and returns on any failure, including when R2 isn't configured."""
    try:
        client, bucket = _client_and_bucket()
        client.delete_object(Bucket=bucket, Key=key)
    except (StorageNotConfiguredError, BotoCoreError, ClientError) as e:
        logger.warning("Could not delete R2 object %s: %s", key, e)


def public_url(key: str) -> str:
    base_url = get_avatar_public_base_url()
    if not base_url:
        raise StorageNotConfiguredError("Avatar uploads are not configured")
    return f"{base_url}/{key}"


def key_from_public_url(url: str | None) -> str | None:
    """The object key if `url` points into our bucket; None for provider photos and anything else."""
    base_url = get_avatar_public_base_url()
    if not url or not base_url or not url.startswith(f"{base_url}/"):
        return None
    return url[len(base_url) + 1:]
