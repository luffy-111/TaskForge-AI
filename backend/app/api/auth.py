"""Authentication endpoints (API.md ch.2)."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_db, get_settings
from app.core.config import Settings
from app.core.exceptions import PermissionDeniedError
from app.core.responses import success
from app.models.user import User
from app.schemas.auth import (
    LoginRequest,
    LoginResponse,
    LogoutRequest,
    PasswordChangeRequest,
    RefreshRequest,
    RefreshResponse,
    RegisterRequest,
    UserPublic,
)
from app.services.account_lifecycle import AccountLifecycleService
from app.services.auth import AuthService

router = APIRouter(prefix="/auth", tags=["auth"])


def _client_meta(request: Request) -> dict[str, str | None]:
    client = request.client
    return {
        "ip_address": client.host if client else None,
        "user_agent": request.headers.get("user-agent"),
    }


@router.post("/register", status_code=201)
async def register(
    request: Request,
    payload: RegisterRequest,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> JSONResponse:
    if not settings.is_public_registration_enabled:
        raise PermissionDeniedError("Public registration is disabled")
    service = AuthService(db, settings)
    user = await service.register(
        email=str(payload.email), password=payload.password, nickname=payload.nickname
    )
    body = UserPublic.model_validate(user).model_dump(mode="json")
    return JSONResponse(status_code=201, content=success(body))


@router.post("/login", status_code=200)
async def login(
    request: Request,
    payload: LoginRequest,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> JSONResponse:
    service = AuthService(db, settings)
    meta = _client_meta(request)
    result: LoginResponse = await service.login(
        email=str(payload.email),
        password=payload.password,
        ip_address=meta["ip_address"],
        user_agent=meta["user_agent"],
    )
    return JSONResponse(status_code=200, content=success(result.model_dump(mode="json")))


@router.post("/refresh", status_code=200)
async def refresh(
    request: Request,
    payload: RefreshRequest,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> JSONResponse:
    service = AuthService(db, settings)
    result: RefreshResponse = await service.refresh(raw_refresh_token=payload.refresh_token)
    return JSONResponse(status_code=200, content=success(result.model_dump(mode="json")))


@router.post("/logout", status_code=200)
async def logout(
    payload: LogoutRequest,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> JSONResponse:
    """Refresh-only logout; no Access Token is required or inspected."""
    service = AuthService(db, settings)
    await service.logout(raw_refresh_token=payload.refresh_token)
    return JSONResponse(status_code=200, content=success(None))


@router.post("/password", status_code=200)
async def change_password(
    payload: PasswordChangeRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    expected_token_version = current_user.token_version
    await AccountLifecycleService(db).change_password(
        current_user,
        old_password=payload.old_password,
        new_password=payload.new_password,
        expected_token_version=expected_token_version,
    )
    return JSONResponse(status_code=200, content=success(None))
