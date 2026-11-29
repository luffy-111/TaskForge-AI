"""消息数据访问（按会话 + 用户双重条件隔离）。"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.message import Message


class MessageRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        *,
        conversation_id: uuid.UUID,
        user_id: uuid.UUID,
        role: str,
        content: str,
        content_type: str = "text",
        token_count: int | None = None,
        metadata: dict[str, object] | None = None,
        created_at: datetime,
        task_id: uuid.UUID | None = None,
        message_id: uuid.UUID | None = None,
    ) -> Message:
        message = Message(
            id=message_id or uuid.uuid4(),
            conversation_id=conversation_id,
            user_id=user_id,
            task_id=task_id,
            role=role,
            content=content,
            content_type=content_type,
            token_count=token_count,
            metadata_=metadata,
            created_at=created_at,
        )
        self.session.add(message)
        await self.session.flush()
        return message

    async def get_by_id(self, message_id: uuid.UUID) -> Message | None:
        """按主键读取消息；仅供内部幂等校验使用，不作为公开授权入口。"""
        result = await self.session.execute(select(Message).where(Message.id == message_id))
        return result.scalar_one_or_none()

    async def list_assistant_messages_for_task(
        self, *, task_id: uuid.UUID, user_id: uuid.UUID
    ) -> list[Message]:
        """返回 Task 已持久化的 assistant 消息（最多两条用于冲突判断）。

        历史库可能没有确定性 UUID，也可能存在重复行；调用方必须完整核对，
        不能只取第一条并把其余冲突行静默忽略。两条已足以判定“存在多条”，
        避免损坏数据导致无界读取。
        """
        result = await self.session.execute(
            select(Message)
            .where(
                Message.task_id == task_id,
                Message.user_id == user_id,
                Message.role == "assistant",
            )
            .order_by(Message.created_at.asc(), Message.id.asc())
            .limit(2)
        )
        return list(result.scalars().all())

    async def list_page(
        self,
        *,
        conversation_id: uuid.UUID,
        user_id: uuid.UUID,
        page: int,
        page_size: int,
        before: datetime | None = None,
    ) -> tuple[list[Message], int]:
        conditions = [
            Message.conversation_id == conversation_id,
            Message.user_id == user_id,
        ]
        if before is not None:
            conditions.append(Message.created_at < before)

        total = int(
            (
                await self.session.execute(
                    select(func.count()).select_from(Message).where(*conditions)
                )
            ).scalar_one()
        )
        rows = (
            await self.session.execute(
                select(Message)
                .where(*conditions)
                # 稳定排序：时间升序，时间相同以 id 升序
                .order_by(Message.created_at.asc(), Message.id.asc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).scalars()
        return list(rows.all()), total
