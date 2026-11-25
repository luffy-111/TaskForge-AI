"""会话持久化与隔离的集成测试（真实 PostgreSQL）。"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

import app.services.conversation as conversation_module
from app.core.exceptions import ConflictError, NotFoundError
from app.repositories.user import UserRepository
from app.services.conversation import ConversationService
from app.services.message import MessageService


async def _create_user(session_factory: async_sessionmaker) -> uuid.UUID:
    async with session_factory() as session:
        user = await UserRepository(session).create(
            email=f"{uuid.uuid4()}@example.com", password_hash="h", nickname=None
        )
        await session.commit()
        return user.id


async def test_create_and_get_conversation(session_factory: async_sessionmaker) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        service = ConversationService(session, user_id)
        conversation = await service.create(None)
        await session.commit()
        conversation_id = conversation.id
        assert conversation.title == "新对话"
        assert conversation.message_count == 0

    async with session_factory() as session:
        detail = await ConversationService(session, user_id).get(conversation_id)
        assert detail.id == conversation_id
        assert detail.user_id == user_id


async def test_custom_title_and_trim(session_factory: async_sessionmaker) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        conversation = await ConversationService(session, user_id).create("  周报分析  ")
        await session.commit()
        assert conversation.title == "周报分析"


async def test_list_orders_by_updated_at_desc(session_factory: async_sessionmaker) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        await ConversationService(session, user_id).create("first")
        await session.commit()
    async with session_factory() as session:
        second = await ConversationService(session, user_id).create("second")
        await session.commit()
        second_id = second.id
    async with session_factory() as session:
        await MessageService(session, user_id).create_message(
            conversation_id=second_id, role="user", content="touch"
        )
        await session.commit()

    async with session_factory() as session:
        items, total = await ConversationService(session, user_id).list_page(page=1, page_size=10)
        assert total == 2
        assert items[0].id == second_id


async def test_list_pagination(session_factory: async_sessionmaker) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        service = ConversationService(session, user_id)
        for index in range(5):
            await service.create(f"c{index}")
        await session.commit()

    async with session_factory() as session:
        page1, total = await ConversationService(session, user_id).list_page(page=1, page_size=2)
        page3, _ = await ConversationService(session, user_id).list_page(page=3, page_size=2)
    assert total == 5
    assert len(page1) == 2
    assert len(page3) == 1


async def test_cross_user_isolation(session_factory: async_sessionmaker) -> None:
    owner_id = await _create_user(session_factory)
    other_id = await _create_user(session_factory)
    async with session_factory() as session:
        conversation = await ConversationService(session, owner_id).create("secret")
        await session.commit()
        conversation_id = conversation.id

    async with session_factory() as session:
        with pytest.raises(NotFoundError):
            await ConversationService(session, other_id).get(conversation_id)
        items, total = await ConversationService(session, other_id).list_page(page=1, page_size=10)
    assert total == 0 and items == []


async def test_conversation_limit(
    session_factory: async_sessionmaker, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = await _create_user(session_factory)
    monkeypatch.setattr(conversation_module, "MAX_CONVERSATIONS_PER_USER", 1)
    async with session_factory() as session:
        await ConversationService(session, user_id).create("only")
        await session.commit()
    async with session_factory() as session:
        with pytest.raises(ConflictError):
            await ConversationService(session, user_id).create("overflow")
