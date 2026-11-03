import re
import uuid
import redis
from sqlalchemy import Connection
from app.models.users.users_model import get_user, set_user_profile, update_user_name
from app.cache.auth_cache import invalidate_cached_user
from app.utils import r2_storage

MAX_AVATAR_BYTES = 2 * 1024 * 1024
AVATAR_UPLOAD_EXPIRES_IN = 300
AVATAR_EXTENSIONS = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}

_UPLOAD_KEY = re.compile(r"^tmp/avatars/(\d+)/([0-9a-f]{32})\.(jpg|png|webp)$")


def get_me(conn: Connection, user_id: int) -> dict:
    user = get_user(conn, user_id)
    if not user:
        raise LookupError("User not found")
    return user


def update_me(conn: Connection, user_id: int, name: str, redis_client: redis.Redis) -> dict:
    user = update_user_name(conn, user_id, name)
    if not user:
        raise LookupError("User not found")
    invalidate_cached_user(redis_client, user_id)
    return user


def create_avatar_upload(user_id: int, mime_type: str, size: int) -> dict:
    """Signs a one-off PUT straight to R2. Uploads land under tmp/, which R2 expires
    after a day, so an upload that is never confirmed cleans itself up."""
    if mime_type not in AVATAR_EXTENSIONS:
        raise ValueError("Avatar must be a JPEG, PNG or WebP image")
    if not 0 < size <= MAX_AVATAR_BYTES:
        raise ValueError(f"Avatar must be at most {MAX_AVATAR_BYTES} bytes")
    key = f"tmp/avatars/{user_id}/{uuid.uuid4().hex}.{AVATAR_EXTENSIONS[mime_type]}"
    upload_url = r2_storage.presign_put(key, mime_type, size, AVATAR_UPLOAD_EXPIRES_IN)
    return {
        "upload_url": upload_url,
        "upload_key": key,
        "headers": {"Content-Type": mime_type},
        "expires_in": AVATAR_UPLOAD_EXPIRES_IN,
    }


def confirm_avatar(conn: Connection, user_id: int, upload_key: str, redis_client: redis.Redis) -> tuple[dict, str | None]:
    """Moves a finished upload out of tmp/ and makes it the user's avatar.

    Returns the user and the key of the replaced avatar, if it was in our bucket, for the
    caller to delete once the response is on its way.
    """
    match = _UPLOAD_KEY.match(upload_key)
    if not match or int(match.group(1)) != user_id:
        raise ValueError("Invalid upload key")
    file_id, extension = match.group(2), match.group(3)
    mime_type = next(m for m, ext in AVATAR_EXTENSIONS.items() if ext == extension)

    uploaded = r2_storage.head(upload_key)
    if uploaded is None:
        raise ValueError("Upload not found or expired")
    if uploaded["size"] > MAX_AVATAR_BYTES or uploaded["content_type"] != mime_type:
        raise ValueError("Uploaded file does not match the requested image")

    current = get_me(conn, user_id)
    final_key = f"avatars/{user_id}/{file_id}.{extension}"
    r2_storage.copy(upload_key, final_key, mime_type)
    r2_storage.delete(upload_key)

    user = set_user_profile(conn, user_id, r2_storage.public_url(final_key))
    invalidate_cached_user(redis_client, user_id)
    return user, r2_storage.key_from_public_url(current["profile"])


def remove_avatar(conn: Connection, user_id: int, redis_client: redis.Redis) -> tuple[dict, str | None]:
    """Clears the avatar. Returns the user and the key of the removed object, if it was ours."""
    current = get_me(conn, user_id)
    user = set_user_profile(conn, user_id, None)
    invalidate_cached_user(redis_client, user_id)
    return user, r2_storage.key_from_public_url(current["profile"])
