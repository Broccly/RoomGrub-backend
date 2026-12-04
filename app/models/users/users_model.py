from sqlalchemy import Connection, text
from app.models.users.schemas import UserRow


def get_user(conn: Connection, user_id: int) -> dict | None:
    row = conn.execute(
        text('SELECT id, email, name, profile, type FROM "Users" WHERE id = :user_id'),
        {"user_id": user_id},
    ).fetchone()
    return UserRow(**row._mapping).model_dump() if row else None


def update_user_name(conn: Connection, user_id: int, name: str) -> dict | None:
    row = conn.execute(
        text("""
            UPDATE "Users" SET name = :name
            WHERE id = :user_id
            RETURNING id, email, name, profile, type
        """),
        {"user_id": user_id, "name": name},
    ).fetchone()
    return UserRow(**row._mapping).model_dump() if row else None


def set_user_profile(conn: Connection, user_id: int, profile: str | None) -> dict | None:
    row = conn.execute(
        text("""
            UPDATE "Users" SET profile = :profile
            WHERE id = :user_id
            RETURNING id, email, name, profile, type
        """),
        {"user_id": user_id, "profile": profile},
    ).fetchone()
    return UserRow(**row._mapping).model_dump() if row else None


# --- Merging one user into another (Phase F account links, Phase E placeholder claims) ---


def get_user_id_by_email(conn: Connection, email: str) -> int | None:
    return conn.execute(
        text('SELECT id FROM "Users" WHERE email = :email'),
        {"email": email},
    ).scalar()


def lock_user_for_update(conn: Connection, user_id: int) -> dict | None:
    # FOR UPDATE: the row is about to have its email changed or be deleted, both of
    # which conflict with the KEY SHARE locks foreign-key inserts take.
    row = conn.execute(
        text("""
            SELECT id, email, name, profile, type FROM "Users"
            WHERE id = :user_id
            FOR UPDATE
        """),
        {"user_id": user_id},
    ).fetchone()
    return UserRow(**row._mapping).model_dump() if row else None


def lock_user_for_no_key_update(conn: Connection, user_id: int) -> dict | None:
    # Serialises merges into the same user without blocking the KEY SHARE locks that
    # its own concurrent requests (a refresh inserting a token) take.
    row = conn.execute(
        text("""
            SELECT id, email, name, profile, type FROM "Users"
            WHERE id = :user_id
            FOR NO KEY UPDATE
        """),
        {"user_id": user_id},
    ).fetchone()
    return UserRow(**row._mapping).model_dump() if row else None


def get_room_ids_for_user(conn: Connection, user_id: int) -> list[int]:
    rows = conn.execute(
        text('SELECT room_id FROM "UserRooms" WHERE user_id = :user_id ORDER BY room_id'),
        {"user_id": user_id},
    ).fetchall()
    return [r.room_id for r in rows]


def get_shared_room_ids(conn: Connection, user_a: int, user_b: int) -> list[int]:
    rows = conn.execute(
        text("""
            SELECT a.room_id
            FROM "UserRooms" a
            JOIN "UserRooms" b ON b.room_id = a.room_id
            WHERE a.user_id = :user_a AND b.user_id = :user_b
            ORDER BY a.room_id
        """),
        {"user_a": user_a, "user_b": user_b},
    ).fetchall()
    return [r.room_id for r in rows]


def reassign_user_rooms(conn: Connection, source_id: int, target_id: int) -> None:
    conn.execute(
        text('UPDATE "UserRooms" SET user_id = :target_id WHERE user_id = :source_id'),
        {"source_id": source_id, "target_id": target_id},
    )


def reassign_spendings(conn: Connection, source_id: int, target_id: int, target_email: str | None) -> None:
    # "user" is the legacy payer email; keep it in step with user_id.
    conn.execute(
        text("""
            UPDATE "Spendings" SET user_id = :target_id, "user" = :target_email
            WHERE user_id = :source_id
        """),
        {"source_id": source_id, "target_id": target_id, "target_email": target_email},
    )


def reassign_spending_splits(conn: Connection, source_id: int, target_id: int) -> None:
    conn.execute(
        text('UPDATE "SpendingSplits" SET user_id = :target_id WHERE user_id = :source_id'),
        {"source_id": source_id, "target_id": target_id},
    )


def reassign_room_balance_summary(conn: Connection, source_id: int, target_id: int) -> None:
    # Active and closed rows alike.
    conn.execute(
        text('UPDATE "RoomBalanceSummary" SET user_id = :target_id WHERE user_id = :source_id'),
        {"source_id": source_id, "target_id": target_id},
    )


def reassign_invites(conn: Connection, source_id: int, target_id: int) -> None:
    conn.execute(
        text('UPDATE "Invite" SET invited_by = :target_id WHERE invited_by = :source_id'),
        {"source_id": source_id, "target_id": target_id},
    )


def reassign_notifications(conn: Connection, source_id: int, target_id: int) -> None:
    conn.execute(
        text("UPDATE notifications SET triggered_by = :target_id WHERE triggered_by = :source_id"),
        {"source_id": source_id, "target_id": target_id},
    )


def reassign_fcm_tokens(conn: Connection, source_id: int, target_id: int) -> None:
    # fcm_token is unique on its own, so moving rows between users cannot collide.
    conn.execute(
        text("UPDATE fcm_tokens SET user_id = :target_id WHERE user_id = :source_id"),
        {"source_id": source_id, "target_id": target_id},
    )


def delete_user(conn: Connection, user_id: int) -> None:
    # refresh_tokens rows go with it (ON DELETE CASCADE).
    conn.execute(text('DELETE FROM "Users" WHERE id = :user_id'), {"user_id": user_id})
