"""Authentication endpoints (API.md ch.2).

NOTE: This module intentionally does NOT use `from __future__ import annotations`.
slowapi wraps the endpoints, and FastAPI resolves string annotations against the
wrapper's globals; string annotations would make the Pydantic body model
unresolvable and it would be treated as a query parameter.
"""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_db, get_settings
from app.core.config import Settings
from app.core.ratelimit import limiter
from app.core.responses import success
from app.models.user import User
from app.schemas.auth import (
    LoginRequest,
    LoginResponse,
    LogoutRequest,
    RefreshRequest,
    RefreshResponse,
    RegisterRequest,
    UserPublic,
)
from app.services.auth import AuthService

router = APIRouter(prefix="/auth", tags=["auth"])


def _client_meta(request: Request) -> dict[str, str | None]:
    client = request.client
    return {
        "ip_address": client.host if client else None,
        "user_agent": request.headers.get("user-agent"),
    }


@router.post("/register", status_code=201)
@limiter.limit("5/minute")
async def register(
    request: Request,
    payload: RegisterRequest,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> JSONResponse:
    service = AuthService(db, settings)
    user = await service.register(
        email=str(payload.email), password=payload.password, nickname=payload.nickname
    )
    body = UserPublic.model_validate(user).model_dump(mode="json")
    return JSONResponse(status_code=201, content=success(body))


@router.post("/login", status_code=200)
@limiter.limit("5/minute")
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
@limiter.limit("30/minute")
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
    request: Request,
    payload: LogoutRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> JSONResponse:
    service = AuthService(db, settings)
    await service.logout(raw_refresh_token=payload.refresh_token)
    return JSONResponse(status_code=200, content=success(None))
