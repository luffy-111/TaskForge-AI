"""User persistence and atomic auth counters."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User


class UserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, user_id: uuid.UUID) -> User | None:
        result = await self.session.execute(
            select(User).where(User.id == user_id, User.deleted_at.is_(None))
        )
        return result.scalar_one_or_none()

    async def get_by_email(self, email: str) -> User | None:
        result = await self.session.execute(
            select(User).where(User.email == email, User.deleted_at.is_(None))
        )
        return result.scalar_one_or_none()

    async def lock_user(self, user_id: uuid.UUID) -> bool:
        """为并发准入锁定用户行；用户不存在时返回 False。

        任务创建与 Dispatcher 准入必须在同一用户行上串行化，否则两边都可能
        在 COUNT 之后继续写入，导致超出用户级并发上限。
        """
        result = await self.session.execute(
            select(User.id).where(User.id == user_id, User.deleted_at.is_(None)).with_for_update()
        )
        return result.scalar_one_or_none() is not None

    async def create(
        self,
        *,
        email: str,
        password_hash: str,
        nickname: str | None,
    ) -> User:
        user = User(email=email, password_hash=password_hash, nickname=nickname)
        self.session.add(user)
        await self.session.flush()
        return user

    async def register_login_failure(
        self,
        user_id: uuid.UUID,
        *,
        max_failures: int,
        lockout_minutes: int,
    ) -> int:
        """Atomically increment the failure counter; lock the account at threshold."""
        now = datetime.now(UTC)
        result = await self.session.execute(
            update(User)
            .where(User.id == user_id)
            .values(login_fail_count=User.login_fail_count + 1)
            .returning(User.login_fail_count)
        )
        count = result.scalar_one()
        if count >= max_failures:
            await self.session.execute(
                update(User)
                .where(User.id == user_id)
                .values(status="locked", locked_until=now + timedelta(minutes=lockout_minutes))
            )
        return count

    async def register_login_success(self, user_id: uuid.UUID) -> None:
        await self.session.execute(
            update(User)
            .where(User.id == user_id)
            .values(
                login_fail_count=0,
                status="active",
                locked_until=None,
                last_login_at=datetime.now(UTC),
            )
        )

    async def bump_token_version(self, user_id: uuid.UUID) -> int:
        """Invalidate every already-issued access token for this user."""
        result = await self.session.execute(
            update(User)
            .where(User.id == user_id)
            .values(token_version=User.token_version + 1)
            .returning(User.token_version)
        )
        return result.scalar_one()
