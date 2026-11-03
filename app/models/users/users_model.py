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
