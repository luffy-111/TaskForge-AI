"""会话数据访问（所有查询强制用户隔离）。"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation import Conversation

DEFAULT_TITLE = "新对话"


class ConversationRepository:
    def __init__(self, session: AsyncSession, user_id: uuid.UUID) -> None:
        self.session = session
        self.user_id = user_id

    async def create(self, title: str | None = None) -> Conversation:
        conversation = Conversation(
            user_id=self.user_id,
            title=title or DEFAULT_TITLE,
        )
        self.session.add(conversation)
        await self.session.flush()
        return conversation

    async def get_by_id(
        self, conversation_id: uuid.UUID, *, for_update: bool = False
    ) -> Conversation | None:
        """按 id 查询，始终附带 user_id 条件，杜绝越权读取。"""
        stmt = select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.user_id == self.user_id,
            Conversation.deleted_at.is_(None),
        )
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def count_active(self) -> int:
        result = await self.session.execute(
            select(func.count())
            .select_from(Conversation)
            .where(Conversation.user_id == self.user_id, Conversation.deleted_at.is_(None))
        )
        return int(result.scalar_one())

    async def get_by_id_any(self, conversation_id: uuid.UUID) -> Conversation | None:
        """Owned lookup including soft-deleted rows (idempotent DELETE)."""
        result = await self.session.execute(
            select(Conversation).where(
                Conversation.id == conversation_id,
                Conversation.user_id == self.user_id,
            )
        )
        return result.scalar_one_or_none()

    async def get_by_id_for_share(self, conversation_id: uuid.UUID) -> Conversation | None:
        """Lock an active conversation against concurrent soft deletion."""
        result = await self.session.execute(
            select(Conversation)
            .where(
                Conversation.id == conversation_id,
                Conversation.user_id == self.user_id,
                Conversation.deleted_at.is_(None),
            )
            .with_for_update(read=True)
        )
        return result.scalar_one_or_none()

    async def get_by_id_for_update(self, conversation_id: uuid.UUID) -> Conversation | None:
        """Lock an active conversation for soft deletion."""
        result = await self.session.execute(
            select(Conversation)
            .where(
                Conversation.id == conversation_id,
                Conversation.user_id == self.user_id,
                Conversation.deleted_at.is_(None),
            )
            .with_for_update()
        )
        return result.scalar_one_or_none()

    async def list_page(self, *, page: int, page_size: int) -> tuple[list[Conversation], int]:
        conditions = (
            Conversation.user_id == self.user_id,
            Conversation.deleted_at.is_(None),
        )
        total = int(
            (
                await self.session.execute(
                    select(func.count()).select_from(Conversation).where(*conditions)
                )
            ).scalar_one()
        )
        rows = (
            await self.session.execute(
                select(Conversation)
                .where(*conditions)
                .order_by(Conversation.updated_at.desc(), Conversation.id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).scalars()
        return list(rows.all()), total
