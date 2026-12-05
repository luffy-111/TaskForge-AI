"""FastAPI dependencies: DB session, settings, current user."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import cast

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.exceptions import AuthenticationError, InvalidTokenError, PermissionDeniedError
from app.core.security import decode_access_token
from app.models.user import User
from app.ratelimit.deps import enforce_user_rate_limit
from app.repositories.user import UserRepository
from app.services.sse import SSEConnectionManager, SSEPrincipal

_bearer = HTTPBearer(auto_error=False)


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    db = request.app.state.db
    async with db.session() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


def get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_session_factory(request: Request) -> async_sessionmaker[AsyncSession]:
    """向自行管理事务的 Service 暴露应用级 session factory。"""
    return cast(async_sessionmaker[AsyncSession], request.app.state.db.session_factory)


def get_sse_manager(request: Request) -> SSEConnectionManager:
    return cast(SSEConnectionManager, request.app.state.sse)


def _validate_user(user: User | None, token_version: int) -> User:
    """复用 REST 认证语义：禁用、token 版本与锁定状态。"""
    if user is None or user.status == "disabled":
        raise InvalidTokenError()
    if token_version != user.token_version:
        # token_version bumped (password change / forced logout) => old token invalid.
        raise InvalidTokenError()
    if user.status == "locked" and user.locked_until is not None:
        if user.locked_until > datetime.now(UTC):
            raise PermissionDeniedError("Account is locked")
    return user


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> User:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AuthenticationError()
    payload = decode_access_token(settings, credentials.credentials)
    subject = payload.get("sub")
    token_version = payload.get("tv")
    if not isinstance(subject, str) or not isinstance(token_version, int):
        raise InvalidTokenError()

    try:
        user_id = uuid.UUID(subject)
    except ValueError as exc:
        raise InvalidTokenError() from exc

    user = await UserRepository(db).get_by_id(user_id)
    validated = _validate_user(user, token_version)
    await enforce_user_rate_limit(request, validated.id)
    return validated


async def get_sse_principal(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    settings: Settings = Depends(get_settings),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> SSEPrincipal:
    """SSE 专用认证：短会话校验后立即关闭，绝不让请求级 Session 跨流存活。

    连接生命周期额外受 Access Token 到期时间约束：初始一次鉴权不会演变为
    无限期授权。中途的 token_version/账户状态变化由流内周期性复核发现。
    """
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AuthenticationError()
    payload = decode_access_token(settings, credentials.credentials)
    subject = payload.get("sub")
    token_version = payload.get("tv")
    expires_at = payload.get("exp")
    if (
        not isinstance(subject, str)
        or not isinstance(token_version, int)
        or isinstance(expires_at, bool)
        or not isinstance(expires_at, int)
    ):
        raise InvalidTokenError()
    try:
        user_id = uuid.UUID(subject)
    except ValueError as exc:
        raise InvalidTokenError() from exc

    async with session_factory() as session:
        user = await UserRepository(session).get_by_id(user_id)
        _validate_user(user, token_version)
        principal = SSEPrincipal(
            user_id=user_id,
            token_version=token_version,
            token_expires_at=datetime.fromtimestamp(expires_at, UTC),
        )
    await enforce_user_rate_limit(request, principal.user_id)
    return principal
