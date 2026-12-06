"""会话业务逻辑。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db_errors import is_contention_error
from app.core.exceptions import (
    ConflictError,
    InvalidStateError,
    InvalidTokenError,
    NotFoundError,
    ServiceUnavailableError,
)
from app.models.conversation import Conversation
from app.repositories.conversation import DEFAULT_TITLE, ConversationRepository
from app.repositories.task import TaskRepository
from app.repositories.user import UserRepository

MAX_CONVERSATIONS_PER_USER = 100


class ConversationService:
    def __init__(self, session: AsyncSession, user_id: uuid.UUID) -> None:
        self.session = session
        self.user_id = user_id
        self.repo = ConversationRepository(session, user_id)
        self.users = UserRepository(session)

    async def create(self, title: str | None) -> Conversation:
        # 用户行锁串行化同一用户的“计数 + 创建”，不同用户互不竞争。
        # The business engine's bounded lock_timeout makes this wait finite;
        # map a contention timeout to the shared 503/50301 contract instead of
        # an opaque 500. Capacity conflicts keep the existing 40901 contract.
        try:
            if not await self.users.lock_user(self.user_id):
                raise NotFoundError("User not found")
            if await self.repo.count_active() >= MAX_CONVERSATIONS_PER_USER:
                raise ConflictError("Conversation limit reached")
            # 服务层兜底规范化：去空白，空标题回落默认值
            normalized = title.strip() if title is not None else ""
            return await self.repo.create(normalized or None)
        except DBAPIError as exc:
            if is_contention_error(exc):
                raise ServiceUnavailableError(
                    "Conversation creation is temporarily unavailable"
                ) from exc
            raise

    async def list_page(self, *, page: int, page_size: int) -> tuple[list[Conversation], int]:
        return await self.repo.list_page(page=page, page_size=page_size)

    async def get(self, conversation_id: uuid.UUID) -> Conversation:
        conversation = await self.repo.get_by_id(conversation_id)
        if conversation is None:
            raise NotFoundError("Conversation not found")
        return conversation

    async def delete(self, conversation_id: uuid.UUID) -> None:
        """Soft-delete an owned conversation; active tasks block deletion.

        Lock order: User -> Conversation. The activity count is re-read while
        holding the Conversation row lock, so a concurrent Task creation that
        also locks the Conversation (User -> Conversation -> Task) cannot slip
        in after the check. No Runtime work is cancelled implicitly.
        """
        user = await self.users.get_by_id_for_update(self.user_id)
        if user is None or user.deleted_at is not None:
            raise NotFoundError("User not found")
        if user.status == "disabled":
            raise InvalidTokenError()

        conversation = await self.repo.get_by_id_for_update(conversation_id)
        if conversation is None:
            existing = await self.repo.get_by_id_any(conversation_id)
            if existing is not None and existing.deleted_at is not None:
                return  # idempotent repeat
            raise NotFoundError("Conversation not found")

        active_tasks = await TaskRepository(
            self.session, self.user_id
        ).count_active_in_conversation(self.user_id, conversation_id)
        if active_tasks > 0:
            raise InvalidStateError("Conversation has active tasks")

        now = datetime.now(UTC)
        conversation.deleted_at = now
        conversation.updated_at = now
        await self.session.flush()


__all__ = ["ConversationService", "DEFAULT_TITLE", "MAX_CONVERSATIONS_PER_USER"]
