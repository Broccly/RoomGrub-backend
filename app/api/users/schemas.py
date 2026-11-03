from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, StringConstraints

UserName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]


class UpdateMeRequest(BaseModel):
    # The avatar changes only through the /users/me/avatar routes.
    model_config = ConfigDict(extra="forbid")

    name: UserName


class MeResponse(BaseModel):
    id: int
    email: str | None
    name: str | None
    # Avatar URL; when missing, the app draws initials from `name`.
    profile: str | None
    # registered | guest | placeholder
    type: str


class AvatarUploadRequest(BaseModel):
    # Metadata of the file the client is about to upload; the bytes go straight to R2.
    mime_type: Literal["image/jpeg", "image/png", "image/webp"]
    size: int


class AvatarUploadResponse(BaseModel):
    # PUT the image here with exactly `headers` and `size` bytes, before `expires_in` seconds pass.
    upload_url: str
    upload_key: str
    headers: dict[str, str]
    expires_in: int


class AvatarConfirmRequest(BaseModel):
    upload_key: str
