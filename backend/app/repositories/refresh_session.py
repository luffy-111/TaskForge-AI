"""Refresh session persistence with row locking for rotation."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import CursorResult, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.refresh_session import RefreshSession


class RefreshSessionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        *,
        user_id: uuid.UUID,
        token_hash: str,
        expires_at: datetime,
        family_id: uuid.UUID | None = None,
        device_info: str | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> RefreshSession:
        session_row = RefreshSession(
            user_id=user_id,
            family_id=family_id or uuid.uuid4(),
            token_hash=token_hash,
            expires_at=expires_at,
            device_info=device_info,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        self.session.add(session_row)
        await self.session.flush()
        return session_row

    async def get_by_hash_for_update(self, token_hash: str) -> RefreshSession | None:
        """Lock the row so concurrent refreshes for the same token serialize.

        AuthService reads the session without a lock before taking the User
        lock. That first load puts the entity in the Session identity map;
        ``FOR UPDATE`` alone would return its stale ``revoked_at`` /
        ``rotated_at`` values. Refresh must re-read the state protected by the
        row lock. Pending Session changes are autoflushed before this read, so
        a legal unflushed modification is not discarded.
        """
        result = await self.session.execute(
            select(RefreshSession)
            .where(RefreshSession.token_hash == token_hash)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_by_hash(self, token_hash: str) -> RefreshSession | None:
        result = await self.session.execute(
            select(RefreshSession).where(RefreshSession.token_hash == token_hash)
        )
        return result.scalar_one_or_none()

    async def count_active_for_user(self, user_id: uuid.UUID) -> int:
        """Count unrevoked, unexpired sessions for CLI previews and audits."""
        result = await self.session.execute(
            select(func.count())
            .select_from(RefreshSession)
            .where(
                RefreshSession.user_id == user_id,
                RefreshSession.revoked_at.is_(None),
                RefreshSession.expires_at > datetime.now(UTC),
            )
        )
        return int(result.scalar_one())

    async def mark_rotated(self, session_row: RefreshSession) -> None:
        session_row.rotated_at = datetime.now(UTC)
        await self.session.flush()

    async def revoke(self, session_row: RefreshSession) -> None:
        session_row.revoked_at = datetime.now(UTC)
        await self.session.flush()

    async def revoke_all_for_user(self, user_id: uuid.UUID) -> int:
        result = await self.session.execute(
            update(RefreshSession)
            .where(RefreshSession.user_id == user_id, RefreshSession.revoked_at.is_(None))
            .values(revoked_at=datetime.now(UTC))
        )
        return cast(CursorResult[Any], result).rowcount or 0

    async def revoke_family(self, user_id: uuid.UUID, family_id: uuid.UUID) -> int:
        """Revoke every still-unrevoked session in one Session Family."""
        result = await self.session.execute(
            update(RefreshSession)
            .where(
                RefreshSession.user_id == user_id,
                RefreshSession.family_id == family_id,
                RefreshSession.revoked_at.is_(None),
            )
            .values(revoked_at=datetime.now(UTC))
        )
        return cast(CursorResult[Any], result).rowcount or 0

    async def count_expired_before(self, cutoff: datetime) -> int:
        """Count eligible expired rows for a bounded retention Dry Run."""
        result = await self.session.execute(
            select(func.count())
            .select_from(RefreshSession)
            .where(RefreshSession.expires_at < cutoff)
        )
        return int(result.scalar_one())

    async def lock_expired_ids(self, cutoff: datetime, limit: int) -> list[uuid.UUID]:
        """Select stable, bounded expired rows without waiting on active locks."""
        result = await self.session.execute(
            select(RefreshSession.id)
            .where(RefreshSession.expires_at < cutoff)
            .order_by(RefreshSession.expires_at.asc(), RefreshSession.id.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return [row[0] for row in result.all()]

    async def delete_ids(self, session_ids: list[uuid.UUID]) -> int:
        if not session_ids:
            return 0
        result = await self.session.execute(
            delete(RefreshSession).where(RefreshSession.id.in_(session_ids))
        )
        return cast(CursorResult[Any], result).rowcount or 0
