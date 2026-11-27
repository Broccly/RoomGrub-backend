from datetime import datetime
from uuid import UUID
from pydantic import BaseModel


class UpsertUserRow(BaseModel):
    id: int
    uid: str
    email: str | None
    name: str | None
    profile: str | None
    type: str
    inserted: bool


class GuestUserRow(BaseModel):
    id: int
    uid: str
    email: str | None
    name: str | None
    profile: str | None
    type: str


class RefreshTokenRow(BaseModel):
    id: int
    user_id: int
    email: str | None
    family_id: UUID
    expires_at: datetime
    used_at: datetime | None
    revoked_at: datetime | None
