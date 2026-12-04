import re
import uuid
import redis
from sqlalchemy import Connection
from app.models.auth.auth_model import lock_refresh_token_families_for_user
from app.models.users import users_model
from app.models.users.users_model import get_user, set_user_profile, update_user_name
from app.cache.auth_cache import invalidate_cached_room_access, invalidate_cached_user
from app.utils import r2_storage

MAX_AVATAR_BYTES = 2 * 1024 * 1024
AVATAR_UPLOAD_EXPIRES_IN = 300
AVATAR_EXTENSIONS = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}

_UPLOAD_KEY = re.compile(r"^tmp/avatars/(\d+)/([0-9a-f]{32})\.(jpg|png|webp)$")


class MergeConflictError(Exception):
    """Both users are members of the same room(s); v1 cannot combine two memberships."""

    def __init__(self, room_ids: list[int]):
        self.room_ids = room_ids
        super().__init__(
            "Both accounts are members of the same room, so they can't be merged: "
            f"room {', '.join(str(r) for r in room_ids)}"
        )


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


def merge_user_into(conn: Connection, source_id: int, target_id: int, redis_client: redis.Redis) -> dict:
    """Moves everything the source user owns to the target and deletes the source.

    Runs in the caller's transaction. Rooms, expenses, splits, balances, invites,
    notifications and FCM tokens follow; the target keeps its own name and avatar.
    Returns {"user": target, "room_ids": rooms touched, "orphaned_avatar_key": the
    source's R2 avatar, if any, for the caller to delete once committed}.
    """
    if source_id == target_id:
        raise ValueError("Cannot merge a user into itself")

    # Session locks before row locks (see lock_refresh_token_families_for_user).
    lock_refresh_token_families_for_user(conn, source_id)
    # Row locks in ascending id order, so two merges never deadlock each other.
    locked = {}
    for user_id in sorted((source_id, target_id)):
        lock = users_model.lock_user_for_update if user_id == source_id else users_model.lock_user_for_no_key_update
        locked[user_id] = lock(conn, user_id)
    source, target = locked[source_id], locked[target_id]
    if source is None or target is None:
        raise LookupError("User not found")

    shared = users_model.get_shared_room_ids(conn, source_id, target_id)
    if shared:
        raise MergeConflictError(shared)

    room_ids = users_model.get_room_ids_for_user(conn, source_id)
    users_model.reassign_user_rooms(conn, source_id, target_id)
    users_model.reassign_spendings(conn, source_id, target_id, target["email"])
    users_model.reassign_spending_splits(conn, source_id, target_id)
    users_model.reassign_room_balance_summary(conn, source_id, target_id)
    users_model.reassign_invites(conn, source_id, target_id)
    users_model.reassign_notifications(conn, source_id, target_id)
    users_model.reassign_fcm_tokens(conn, source_id, target_id)
    users_model.delete_user(conn, source_id)

    invalidate_cached_user(redis_client, source_id)
    invalidate_cached_user(redis_client, target_id)
    for room_id in room_ids:
        invalidate_cached_room_access(redis_client, source_id, room_id)
        invalidate_cached_room_access(redis_client, target_id, room_id)

    return {
        "user": target,
        "room_ids": room_ids,
        "orphaned_avatar_key": r2_storage.key_from_public_url(source["profile"]),
    }
