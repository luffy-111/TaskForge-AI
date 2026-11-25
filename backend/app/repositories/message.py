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
    ) -> Message:
        message = Message(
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
