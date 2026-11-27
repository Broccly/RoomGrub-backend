import redis
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy import Connection
from db.engine import db_conn
from db.redis_client import redis_conn
from app.dependencies.current_user import get_current_user
from app.api.users.schemas import (
    AvatarConfirmRequest,
    AvatarUploadRequest,
    AvatarUploadResponse,
    MeResponse,
    UpdateMeRequest,
)
from app.services.users import users_services
from app.utils import r2_storage
from app.utils.r2_storage import StorageError, StorageNotConfiguredError

router = APIRouter(prefix="/api/v1/users", tags=["Users"])


def _storage_http_error(e: Exception) -> HTTPException:
    if isinstance(e, StorageNotConfiguredError):
        return HTTPException(status_code=503, detail=str(e))
    return HTTPException(status_code=502, detail=str(e))


@router.get("/me", response_model=MeResponse)
def get_me(
    conn: Connection = Depends(db_conn),
    current_user: dict = Depends(get_current_user),
) -> MeResponse:
    try:
        return users_services.get_me(conn, current_user["id"])
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.patch("/me", response_model=MeResponse)
def update_me(
    body: UpdateMeRequest,
    conn: Connection = Depends(db_conn),
    current_user: dict = Depends(get_current_user),
    redis_client: redis.Redis = Depends(redis_conn),
) -> MeResponse:
    try:
        return users_services.update_me(conn, current_user["id"], body.name, redis_client)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/me/avatar/upload-url", response_model=AvatarUploadResponse)
def create_avatar_upload(
    body: AvatarUploadRequest,
    current_user: dict = Depends(get_current_user),
) -> AvatarUploadResponse:
    try:
        return users_services.create_avatar_upload(current_user["id"], body.mime_type, body.size)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except (StorageNotConfiguredError, StorageError) as e:
        raise _storage_http_error(e)


@router.post("/me/avatar/confirm", response_model=MeResponse)
def confirm_avatar(
    body: AvatarConfirmRequest,
    background_tasks: BackgroundTasks,
    conn: Connection = Depends(db_conn),
    current_user: dict = Depends(get_current_user),
    redis_client: redis.Redis = Depends(redis_conn),
) -> MeResponse:
    try:
        user, replaced_key = users_services.confirm_avatar(conn, current_user["id"], body.upload_key, redis_client)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except (StorageNotConfiguredError, StorageError) as e:
        raise _storage_http_error(e)
    # Best-effort and after the response is sent, so the client doesn't wait on R2. It
    # still runs before db_conn() commits: if that commit failed, the profile would point
    # at the deleted object until the user uploads again (a dropped connection, not a
    # constraint, is the only way an already-applied UPDATE fails to commit).
    if replaced_key:
        background_tasks.add_task(r2_storage.delete, replaced_key)
    return user


@router.delete("/me/avatar", response_model=MeResponse)
def remove_avatar(
    background_tasks: BackgroundTasks,
    conn: Connection = Depends(db_conn),
    current_user: dict = Depends(get_current_user),
    redis_client: redis.Redis = Depends(redis_conn),
) -> MeResponse:
    try:
        user, removed_key = users_services.remove_avatar(conn, current_user["id"], redis_client)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    if removed_key:
        background_tasks.add_task(r2_storage.delete, removed_key)
    return user
