import redis
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from sqlalchemy import Connection
from db.engine import db_conn
from db.redis_client import redis_conn
from app.api.auth.schemas import (
    ErrorResponse,
    GuestSignupRequest,
    LinkRequest,
    LinkResponse,
    LoginRequest,
    LoginResponse,
    LogoutRequest,
    RefreshRequest,
    TokenResponse,
)
from app.services.auth import auth_services
from app.services.users.users_services import MergeConflictError
from app.dependencies.current_user import get_current_user
from app.dependencies.rate_limit import guest_signup_rate_limit
from app.utils import r2_storage

router = APIRouter(prefix="/api/v1/auth", tags=["Auth"])


@router.post("/login", response_model=LoginResponse)
def login_endpoint(
    body: LoginRequest,
    conn: Connection = Depends(db_conn),
    redis_client: redis.Redis = Depends(redis_conn),
) -> LoginResponse:
    return auth_services.login(conn, body.provider, body.token, redis_client)


@router.post(
    "/guest",
    response_model=LoginResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(guest_signup_rate_limit)],
    responses={429: {"model": ErrorResponse}},
)
def guest_signup_endpoint(
    body: GuestSignupRequest,
    conn: Connection = Depends(db_conn),
) -> LoginResponse:
    return auth_services.guest_signup(conn, body.name)


@router.post(
    "/link",
    response_model=LinkResponse,
    responses={403: {"model": ErrorResponse}, 409: {"model": ErrorResponse}},
)
def link_endpoint(
    body: LinkRequest,
    background_tasks: BackgroundTasks,
    conn: Connection = Depends(db_conn),
    current_user: dict = Depends(get_current_user),
    redis_client: redis.Redis = Depends(redis_conn),
) -> LinkResponse:
    try:
        result, orphaned_avatar_key = auth_services.link_guest(
            conn, current_user["id"], body.provider, body.token, redis_client
        )
    except PermissionError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except MergeConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except LookupError as e:
        # The guest was merged away by a concurrent link.
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(e))
    if orphaned_avatar_key:
        background_tasks.add_task(r2_storage.delete, orphaned_avatar_key)
    return result


@router.post("/refresh", response_model=TokenResponse, responses={401: {"model": ErrorResponse}})
def refresh_endpoint(
    body: RefreshRequest,
    conn: Connection = Depends(db_conn),
) -> TokenResponse | JSONResponse:
    try:
        return auth_services.refresh(conn, body.refresh_token)
    except auth_services.InvalidRefreshTokenError as e:
        # Returned, not raised: raising would make db_conn() roll back, undoing the
        # family revocation that reuse detection has just written.
        return JSONResponse(status_code=status.HTTP_401_UNAUTHORIZED, content={"detail": str(e)})


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout_endpoint(
    body: LogoutRequest,
    conn: Connection = Depends(db_conn),
) -> None:
    auth_services.logout(conn, body.refresh_token)
