"""消息持久化、排序、分页与并发写入的集成测试。"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.exceptions import NotFoundError, ValidationAppError
from app.models.conversation import Conversation
from app.models.message import Message
from app.repositories.user import UserRepository
from app.services.conversation import ConversationService
from app.services.message import MAX_CONTENT_LENGTH, MessageService


async def _seed(session_factory: async_sessionmaker) -> tuple[uuid.UUID, uuid.UUID]:
    async with session_factory() as session:
        user = await UserRepository(session).create(
            email=f"{uuid.uuid4()}@example.com", password_hash="h", nickname=None
        )
        conversation = await ConversationService(session, user.id).create(None)
        await session.commit()
        return user.id, conversation.id


async def test_message_persists_and_updates_conversation(
    session_factory: async_sessionmaker,
) -> None:
    user_id, conversation_id = await _seed(session_factory)
    async with session_factory() as session:
        message, conversation = await MessageService(session, user_id).create_message(
            conversation_id=conversation_id,
            role="user",
            content="  第一条消息标题\n正文内容",
            metadata={"source": "test"},
        )
        await session.commit()
        message_id = message.id

    async with session_factory() as session:
        stored = await session.get(Message, message_id)
        conversation_row = await session.get(Conversation, conversation_id)
        assert stored is not None
        assert stored.user_id == user_id
        # 消息内容按原文保存（包含首尾空白），标题派生时才做去空白处理
        assert stored.content == "  第一条消息标题\n正文内容"
        assert stored.content_type == "text"
        assert stored.metadata_ == {"source": "test"}
        assert conversation_row is not None
        assert conversation_row.message_count == 1
        assert conversation_row.last_message_at == stored.created_at
        assert conversation_row.updated_at == stored.created_at
        # 首条消息自动生成标题
        assert conversation_row.title == "第一条消息标题"

    # 第二条消息不再改变标题
    async with session_factory() as session:
        await MessageService(session, user_id).create_message(
            conversation_id=conversation_id, role="assistant", content="回复"
        )
        await session.commit()
    async with session_factory() as session:
        conversation_row = await session.get(Conversation, conversation_id)
        assert conversation_row is not None
        assert conversation_row.message_count == 2
        assert conversation_row.title == "第一条消息标题"


async def test_message_ordering_and_pagination(session_factory: async_sessionmaker) -> None:
    user_id, conversation_id = await _seed(session_factory)
    contents = [f"m{i}" for i in range(5)]
    for content in contents:
        async with session_factory() as session:
            await MessageService(session, user_id).create_message(
                conversation_id=conversation_id, role="user", content=content
            )
            await session.commit()
        # 确保 created_at 单调递增，避免操作系统时钟精度导致同刻并列
        await asyncio.sleep(0.02)

    async with session_factory() as session:
        service = MessageService(session, user_id)
        page1, total = await service.list_messages(
            conversation_id=conversation_id, page=1, page_size=2
        )
        page3, _ = await service.list_messages(conversation_id=conversation_id, page=3, page_size=2)
    assert total == 5
    assert [m.content for m in page1] == ["m0", "m1"]
    assert [m.content for m in page3] == ["m4"]

    # before 游标：仅返回早于该时间的消息
    async with session_factory() as session:
        third = (await session.execute(select(Message).where(Message.content == "m2"))).scalar_one()
        before = third.created_at
        filtered, filtered_total = await MessageService(session, user_id).list_messages(
            conversation_id=conversation_id, page=1, page_size=10, before=before
        )
    assert filtered_total == 2
    assert [m.content for m in filtered] == ["m0", "m1"]


async def test_message_cross_user_isolation(session_factory: async_sessionmaker) -> None:
    user_id, conversation_id = await _seed(session_factory)
    async with session_factory() as session:
        await MessageService(session, user_id).create_message(
            conversation_id=conversation_id, role="user", content="private"
        )
        await session.commit()

    async with session_factory() as session:
        other = await UserRepository(session).create(
            email=f"{uuid.uuid4()}@example.com", password_hash="h", nickname=None
        )
        await session.commit()
        other_id = other.id

    async with session_factory() as session:
        with pytest.raises(NotFoundError):
            await MessageService(session, other_id).list_messages(
                conversation_id=conversation_id, page=1, page_size=10
            )
        with pytest.raises(NotFoundError):
            await MessageService(session, other_id).create_message(
                conversation_id=conversation_id, role="user", content="intrusion"
            )


async def test_invalid_conversation_rejected(session_factory: async_sessionmaker) -> None:
    user_id, _ = await _seed(session_factory)
    async with session_factory() as session:
        with pytest.raises(NotFoundError):
            await MessageService(session, user_id).create_message(
                conversation_id=uuid.uuid4(), role="user", content="orphan"
            )


async def test_content_and_role_validation(session_factory: async_sessionmaker) -> None:
    user_id, conversation_id = await _seed(session_factory)
    async with session_factory() as session:
        service = MessageService(session, user_id)
        with pytest.raises(ValidationAppError):
            await service.create_message(
                conversation_id=conversation_id, role="user", content="x" * (MAX_CONTENT_LENGTH + 1)
            )
        with pytest.raises(ValidationAppError):
            await service.create_message(
                conversation_id=conversation_id, role="user", content="   "
            )
        with pytest.raises(ValidationAppError):
            await service.create_message(
                conversation_id=conversation_id, role="hacker", content="no"
            )


async def test_concurrent_message_writes_keep_count_consistent(
    session_factory: async_sessionmaker,
) -> None:
    user_id, conversation_id = await _seed(session_factory)

    async def write(index: int) -> None:
        async with session_factory() as session:
            await MessageService(session, user_id).create_message(
                conversation_id=conversation_id, role="user", content=f"concurrent-{index}"
            )
            await session.commit()

    await asyncio.gather(*[write(index) for index in range(10)])

    async with session_factory() as session:
        message_count = (
            await session.execute(
                select(func.count())
                .select_from(Message)
                .where(Message.conversation_id == conversation_id)
            )
        ).scalar_one()
        conversation_row = await session.get(Conversation, conversation_id)
        rows, total = await MessageService(session, user_id).list_messages(
            conversation_id=conversation_id, page=1, page_size=50
        )
    assert message_count == 10
    assert conversation_row is not None and conversation_row.message_count == 10
    assert total == 10
    # 稳定排序：时间非递减
    timestamps = [row.created_at for row in rows]
    assert timestamps == sorted(timestamps)
