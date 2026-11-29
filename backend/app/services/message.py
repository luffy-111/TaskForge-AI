"""消息业务逻辑：持久化、会话计数与标题维护。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError, ValidationAppError
from app.models.conversation import Conversation
from app.models.message import Message
from app.repositories.conversation import DEFAULT_TITLE, ConversationRepository
from app.repositories.message import MessageRepository

MAX_CONTENT_LENGTH = 32000
VALID_ROLES = {"user", "assistant", "system"}
VALID_CONTENT_TYPES = {"text", "markdown"}
AUTO_TITLE_MAX_LENGTH = 50


def _derive_title(content: str) -> str:
    """从首条消息提取标题：取首个非空行并截断。"""
    for line in content.splitlines():
        line = line.strip()
        if line:
            return line[:AUTO_TITLE_MAX_LENGTH]
    return DEFAULT_TITLE


class MessageService:
    def __init__(self, session: AsyncSession, user_id: uuid.UUID) -> None:
        self.session = session
        self.user_id = user_id
        self.conversations = ConversationRepository(session, user_id)
        self.messages = MessageRepository(session)

    async def create_message(
        self,
        *,
        conversation_id: uuid.UUID,
        role: str,
        content: str,
        content_type: str = "text",
        token_count: int | None = None,
        metadata: dict[str, object] | None = None,
        task_id: uuid.UUID | None = None,
        message_id: uuid.UUID | None = None,
        created_at: datetime | None = None,
    ) -> tuple[Message, Conversation]:
        """写入消息并原子维护会话统计。

        调用方负责提交事务。会话行使用 SELECT ... FOR UPDATE 锁定，
        保证并发写入时 message_count 不丢失更新、updated_at 一致。
        """
        if role not in VALID_ROLES:
            raise ValidationAppError(f"Invalid role: {role}")
        if content_type not in VALID_CONTENT_TYPES:
            raise ValidationAppError(f"Invalid content_type: {content_type}")
        if not content or not content.strip():
            raise ValidationAppError("Message content must not be empty")
        if len(content) > MAX_CONTENT_LENGTH:
            raise ValidationAppError("Message content exceeds 32000 characters")

        conversation = await self.conversations.get_by_id(conversation_id, for_update=True)
        if conversation is None:
            raise NotFoundError("Conversation not found")

        now = created_at or datetime.now(UTC)
        message = await self.messages.create(
            conversation_id=conversation.id,
            # 强制使用会话归属用户，绝不接受外部传入的 user_id
            user_id=conversation.user_id,
            role=role,
            content=content,
            content_type=content_type,
            token_count=token_count,
            metadata=metadata,
            created_at=now,
            task_id=task_id,
            message_id=message_id,
        )

        conversation.message_count += 1
        conversation.last_message_at = now
        conversation.updated_at = now
        if conversation.message_count == 1 and conversation.title.strip() == DEFAULT_TITLE:
            conversation.title = _derive_title(content)
        await self.session.flush()
        return message, conversation

    async def list_messages(
        self,
        *,
        conversation_id: uuid.UUID,
        page: int,
        page_size: int,
        before: datetime | None = None,
    ) -> tuple[list[Message], int]:
        # 先按用户校验会话归属，再查询消息（消息查询同时附带 user_id）
        conversation = await self.conversations.get_by_id(conversation_id)
        if conversation is None:
            raise NotFoundError("Conversation not found")
        return await self.messages.list_page(
            conversation_id=conversation_id,
            user_id=conversation.user_id,
            page=page,
            page_size=page_size,
            before=before,
        )
