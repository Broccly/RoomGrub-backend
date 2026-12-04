import uuid
from datetime import datetime, timedelta, timezone
from sqlalchemy import Connection
from sqlalchemy.exc import IntegrityError
from app.models.auth.auth_model import (
    delete_dead_refresh_tokens,
    get_refresh_token_for_update,
    insert_guest_user,
    insert_refresh_token,
    lock_refresh_token_families_for_user,
    lock_refresh_token_family,
    mark_refresh_token_used,
    revoke_all_refresh_tokens_for_user,
    revoke_refresh_token_family,
    set_spendings_payer_email,
    upgrade_guest_to_registered,
    upsert_user,
)
from app.models.users.users_model import get_user_id_by_email, lock_user_for_update
from app.services.users.users_services import merge_user_into
from app.utils.auth_providers import verify_provider_token
from app.utils.jwt_utils import access_token_expires_in, create_jwt, generate_refresh_token, hash_refresh_token
from app.events.publisher import publish_event
from app.cache.auth_cache import invalidate_cached_user
from db.config import get_refresh_token_expiry_days
import redis

# A spent refresh token presented again within this window is a concurrent retry
# (two tabs, a request retried after a dropped response), not a replay.
REFRESH_REUSE_GRACE_SECONDS = 30


class InvalidRefreshTokenError(Exception):
    pass


def _issue_refresh_token(conn: Connection, user_id: int, family_id: uuid.UUID, now: datetime) -> str:
    token = generate_refresh_token()
    insert_refresh_token(
        conn,
        user_id=user_id,
        token_hash=hash_refresh_token(token),
        family_id=family_id,
        expires_at=now + timedelta(days=get_refresh_token_expiry_days()),
    )
    return token


def _token_pair(user: dict, refresh_token: str) -> dict:
    return {
        "access_token": create_jwt(user),
        "token_type": "bearer",
        "expires_in": access_token_expires_in(),
        "refresh_token": refresh_token,
    }


def login(conn: Connection, provider: str, token: str, redis_client: redis.Redis) -> dict:
    user_info = verify_provider_token(provider, token)
    user = upsert_user(
        conn,
        email=user_info["email"],
        name=user_info["name"],
        profile=user_info["picture"],
    )
    # The upsert may have filled an empty name or photo; drop the copy get_current_user caches.
    invalidate_cached_user(redis_client, user["id"])
    if user["inserted"]:
        publish_event(redis_client, event_type="welcome", payload={"email": user_info["email"], "name": user_info["name"]})

    now = datetime.now(timezone.utc)
    delete_dead_refresh_tokens(conn, user["id"], now)
    # Each login starts its own family, so every device has an independent session.
    refresh_token = _issue_refresh_token(conn, user["id"], uuid.uuid4(), now)

    return {**_token_pair(user, refresh_token), "user": user}


def guest_signup(conn: Connection, name: str) -> dict:
    # No welcome event: a guest has no email address to send it to.
    user = insert_guest_user(conn, name)
    now = datetime.now(timezone.utc)
    refresh_token = _issue_refresh_token(conn, user["id"], uuid.uuid4(), now)
    return {**_token_pair(user, refresh_token), "user": user}


def link_guest(
    conn: Connection, guest_id: int, provider: str, token: str, redis_client: redis.Redis
) -> tuple[dict, str | None]:
    """Signs a guest in with Google/Facebook and keeps its data.

    No account has the provider's email → the guest becomes that registered user in
    place (same id, so rooms, splits and balances are untouched). An account already has
    it → the guest is merged into that account. Either way the guest's sessions end and
    a new one starts for the resulting user.

    Returns the login body (plus "outcome": "upgraded" | "merged") and, after a merge,
    the guest's R2 avatar key for the caller to delete once committed.
    """
    user_info = verify_provider_token(provider, token)
    email = user_info["email"]

    # Session locks before the row lock (see lock_refresh_token_families_for_user).
    lock_refresh_token_families_for_user(conn, guest_id)
    guest = lock_user_for_update(conn, guest_id)
    if guest is None:
        raise LookupError("User not found")
    if guest["type"] != "guest":
        raise PermissionError("Only a guest account can be linked")

    now = datetime.now(timezone.utc)
    user = None
    existing_id = get_user_id_by_email(conn, email)
    if existing_id is None:
        try:
            with conn.begin_nested():
                user = upgrade_guest_to_registered(conn, guest_id, email, user_info["picture"])
        except IntegrityError:
            # A concurrent /auth/login created the account after our lookup.
            existing_id = get_user_id_by_email(conn, email)
            if existing_id is None:
                raise

    orphaned_avatar_key = None
    if user is not None:
        outcome = "upgraded"
        # set_spendings_payer_email(conn, guest_id, email)
        revoke_all_refresh_tokens_for_user(conn, guest_id, now)
        invalidate_cached_user(redis_client, guest_id)
        publish_event(redis_client, event_type="welcome", payload={"email": email, "name": user["name"]})
    else:
        outcome = "merged"
        # Deleting the guest also deletes its refresh tokens, ending its session.
        merged = merge_user_into(conn, guest_id, existing_id, redis_client)
        orphaned_avatar_key = merged["orphaned_avatar_key"]
        # Same as a returning login: the provider only fills an empty name or photo.
        user = upsert_user(conn, email=email, name=user_info["name"], profile=user_info["picture"])
        user.pop("inserted", None)
        delete_dead_refresh_tokens(conn, user["id"], now)

    refresh_token = _issue_refresh_token(conn, user["id"], uuid.uuid4(), now)
    return {**_token_pair(user, refresh_token), "user": user, "outcome": outcome}, orphaned_avatar_key


def refresh(conn: Connection, refresh_token: str) -> dict:
    token_hash = hash_refresh_token(refresh_token)
    # Serialises this with every other refresh and logout of the same session, so a
    # revocation can never miss a token issued by a concurrent refresh.
    lock_refresh_token_family(conn, token_hash)
    now = datetime.now(timezone.utc)
    row = get_refresh_token_for_update(conn, token_hash)
    if row is None or row["revoked_at"] is not None or row["expires_at"] <= now:
        raise InvalidRefreshTokenError("Invalid refresh token")

    if row["used_at"] is None:
        mark_refresh_token_used(conn, row["id"], now)
    elif now - row["used_at"] > timedelta(seconds=REFRESH_REUSE_GRACE_SECONDS):
        # Replay of a spent token: one of the two holders is not the user, so end
        # the whole session. The caller must let this write commit.
        revoke_refresh_token_family(conn, row["family_id"], now)
        raise InvalidRefreshTokenError("Invalid refresh token")

    new_refresh_token = _issue_refresh_token(conn, row["user_id"], row["family_id"], now)
    return _token_pair({"id": row["user_id"], "email": row["email"]}, new_refresh_token)


def logout(conn: Connection, refresh_token: str) -> None:
    token_hash = hash_refresh_token(refresh_token)
    lock_refresh_token_family(conn, token_hash)
    row = get_refresh_token_for_update(conn, token_hash)
    if row is not None:
        revoke_refresh_token_family(conn, row["family_id"], datetime.now(timezone.utc))
