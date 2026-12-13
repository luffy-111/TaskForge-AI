"""User persistence and atomic auth counters."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.email import normalize_email
from app.models.user import User


class UserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, user_id: uuid.UUID) -> User | None:
        result = await self.session.execute(
            select(User).where(User.id == user_id, User.deleted_at.is_(None))
        )
        return result.scalar_one_or_none()

    async def get_by_id_for_update(self, user_id: uuid.UUID) -> User | None:
        """Lock an account row, including soft-deleted rows for lifecycle checks.

        ``FOR UPDATE`` only acquires the database row lock. An entity loaded
        earlier in the same Session (for example by ``get_by_email`` before
        password verification) would otherwise stay in the identity map with
        pre-lock status/lockout/hash values. ``populate_existing`` makes the
        authenticated decisions use the row state protected by the lock.
        Pending Session changes are autoflushed before this read, so a legal
        unflushed modification is not discarded.
        """
        result = await self.session.execute(
            select(User)
            .where(User.id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_by_id_any(self, user_id: uuid.UUID) -> User | None:
        """Read an account row including soft-deleted rows (preview/audit only)."""
        result = await self.session.execute(select(User).where(User.id == user_id))
        return result.scalar_one_or_none()

    async def get_by_email(self, email: str) -> User | None:
        normalized = normalize_email(email)
        result = await self.session.execute(
            select(User).where(User.email == normalized, User.deleted_at.is_(None))
        )
        user = result.scalar_one_or_none()
        if user is not None:
            return user
        # Compatibility fallback for any pre-existing mixed-case rows without mutating them.
        fallback = await self.session.execute(
            select(User)
            .where(func.lower(User.email) == normalized, User.deleted_at.is_(None))
            .order_by(User.created_at.asc())
            .limit(1)
        )
        return fallback.scalar_one_or_none()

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
        user = User(email=normalize_email(email), password_hash=password_hash, nickname=nickname)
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
            .where(
                User.id == user_id,
                User.deleted_at.is_(None),
                User.status != "disabled",
            )
            .values(login_fail_count=User.login_fail_count + 1)
            .returning(User.login_fail_count)
        )
        count = result.scalar_one_or_none()
        if count is None:
            return 0
        if count >= max_failures:
            await self.session.execute(
                update(User)
                .where(
                    User.id == user_id,
                    User.deleted_at.is_(None),
                    User.status != "disabled",
                )
                .values(status="locked", locked_until=now + timedelta(minutes=lockout_minutes))
            )
        return count

    async def register_login_success(self, user_id: uuid.UUID) -> bool:
        result = await self.session.execute(
            update(User)
            .where(
                User.id == user_id,
                User.deleted_at.is_(None),
                User.status != "disabled",
            )
            .values(
                login_fail_count=0,
                status="active",
                locked_until=None,
                last_login_at=datetime.now(UTC),
            )
            .returning(User.id)
        )
        return result.scalar_one_or_none() is not None

    async def bump_token_version(self, user_id: uuid.UUID) -> int:
        """Invalidate every already-issued access token for this user."""
        result = await self.session.execute(
            update(User)
            .where(User.id == user_id)
            .values(token_version=User.token_version + 1)
            .returning(User.token_version)
        )
        return result.scalar_one()
