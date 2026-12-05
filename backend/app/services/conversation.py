"""会话业务逻辑。"""

from __future__ import annotations

import uuid

from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db_errors import is_contention_error
from app.core.exceptions import ConflictError, NotFoundError, ServiceUnavailableError
from app.models.conversation import Conversation
from app.repositories.conversation import DEFAULT_TITLE, ConversationRepository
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


__all__ = ["ConversationService", "DEFAULT_TITLE", "MAX_CONVERSATIONS_PER_USER"]
