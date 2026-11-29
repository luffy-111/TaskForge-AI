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
from app.repositories.user import UserRepository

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
    if user is None or user.status == "disabled":
        raise InvalidTokenError()
    if token_version != user.token_version:
        # token_version bumped (password change / forced logout) => old token invalid.
        raise InvalidTokenError()
    if user.status == "locked" and user.locked_until is not None:
        if user.locked_until > datetime.now(UTC):
            raise PermissionDeniedError("Account is locked")
    return user
