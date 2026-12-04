from typing import Literal
from pydantic import BaseModel, ConfigDict
from app.api.users.schemas import UserName


class LoginRequest(BaseModel):
    provider: str
    token: str


class GuestSignupRequest(BaseModel):
    # No avatar here: avatars are R2 uploads that need an access token, so a guest
    # adds one afterwards through /users/me/avatar.
    model_config = ConfigDict(extra="forbid")

    name: UserName


class LinkRequest(BaseModel):
    provider: str
    token: str


class RefreshRequest(BaseModel):
    refresh_token: str


class LogoutRequest(BaseModel):
    refresh_token: str


class UserResponse(BaseModel):
    id: int
    email: str | None
    name: str | None
    profile: str | None
    # registered | guest
    type: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    refresh_token: str


class LoginResponse(TokenResponse):
    user: UserResponse


class LinkResponse(LoginResponse):
    # upgraded: the guest became the registered user in place (same id).
    # merged: an account with that email existed; the guest was merged into it.
    outcome: Literal["upgraded", "merged"]


class ErrorResponse(BaseModel):
    detail: str
