"""会话与消息 API 验收（认证、隔离、分页、更新时间）。"""

from __future__ import annotations

import uuid

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.services.message import MessageService

CONVERSATIONS = "/api/v1/conversations"


async def _auth(client: AsyncClient) -> tuple[dict[str, str], str]:
    email = f"conv-{uuid.uuid4().hex[:8]}@example.com"
    register = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "Password123", "nickname": "u"},
    )
    assert register.status_code == 201
    login = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": "Password123"}
    )
    assert login.status_code == 200
    data = login.json()["data"]
    return {"Authorization": f"Bearer {data['access_token']}"}, data["user"]["id"]


async def _create_conversation(
    client: AsyncClient, headers: dict[str, str], title: str | None = None
) -> str:
    payload = {} if title is None else {"title": title}
    response = await client.post(CONVERSATIONS, json=payload, headers=headers)
    assert response.status_code == 201
    return response.json()["data"]["id"]


async def test_requires_authentication(client: AsyncClient) -> None:
    assert (await client.get(CONVERSATIONS)).status_code == 401
    assert (await client.post(CONVERSATIONS, json={})).status_code == 401
    assert (await client.get(f"{CONVERSATIONS}/{uuid.uuid4()}")).status_code == 401


async def test_create_default_and_custom_title(client: AsyncClient) -> None:
    headers, _ = await _auth(client)
    default = await client.post(CONVERSATIONS, json={}, headers=headers)
    assert default.status_code == 201
    assert default.json()["data"]["title"] == "新对话"
    custom = await client.post(CONVERSATIONS, json={"title": "  周报  "}, headers=headers)
    assert custom.status_code == 201
    assert custom.json()["data"]["title"] == "周报"


async def test_list_only_own_and_paginate(client: AsyncClient) -> None:
    owner, _ = await _auth(client)
    other, _ = await _auth(client)
    for index in range(3):
        await _create_conversation(client, owner, f"owner-{index}")
    await _create_conversation(client, other, "other")

    response = await client.get(CONVERSATIONS, params={"page": 1, "page_size": 2}, headers=owner)
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["total"] == 3 and data["total_pages"] == 2 and len(data["items"]) == 2

    other_list = await client.get(CONVERSATIONS, headers=other)
    assert other_list.json()["data"]["total"] == 1


async def test_detail_and_cross_user_denied(client: AsyncClient) -> None:
    owner, _ = await _auth(client)
    attacker, _ = await _auth(client)
    conversation_id = await _create_conversation(client, owner, "secret")

    own = await client.get(f"{CONVERSATIONS}/{conversation_id}", headers=owner)
    assert own.status_code == 200
    assert own.json()["data"]["id"] == conversation_id

    denied = await client.get(f"{CONVERSATIONS}/{conversation_id}", headers=attacker)
    assert denied.status_code == 404
    assert denied.json()["code"] == 40401

    missing = await client.get(f"{CONVERSATIONS}/{uuid.uuid4()}", headers=owner)
    assert missing.status_code == 404


async def test_updated_at_and_auto_title_after_message(
    client: AsyncClient, session_factory: async_sessionmaker
) -> None:
    headers, user_id = await _auth(client)
    conversation_id = await _create_conversation(client, headers)
    before = await client.get(f"{CONVERSATIONS}/{conversation_id}", headers=headers)
    before_updated = before.json()["data"]["updated_at"]

    async with session_factory() as session:
        await MessageService(session, uuid.UUID(user_id)).create_message(
            conversation_id=uuid.UUID(conversation_id),
            role="user",
            content="自动标题来源\n后续内容",
        )
        await session.commit()

    after = await client.get(f"{CONVERSATIONS}/{conversation_id}", headers=headers)
    data = after.json()["data"]
    assert data["message_count"] == 1
    assert data["title"] == "自动标题来源"
    assert data["updated_at"] >= before_updated


async def test_messages_endpoint_and_isolation(
    client: AsyncClient, session_factory: async_sessionmaker
) -> None:
    owner_headers, owner_id = await _auth(client)
    attacker_headers, _ = await _auth(client)
    conversation_id = await _create_conversation(client, owner_headers, "chat")

    async with session_factory() as session:
        service = MessageService(session, uuid.UUID(owner_id))
        for index in range(3):
            await service.create_message(
                conversation_id=uuid.UUID(conversation_id),
                role="user",
                content=f"msg-{index}",
            )
        await session.commit()

    response = await client.get(
        f"{CONVERSATIONS}/{conversation_id}/messages",
        params={"page": 1, "page_size": 2},
        headers=owner_headers,
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["total"] == 3 and len(data["items"]) == 2
    assert [item["content"] for item in data["items"]] == ["msg-0", "msg-1"]
    assert data["items"][0]["role"] == "user"

    denied = await client.get(
        f"{CONVERSATIONS}/{conversation_id}/messages", headers=attacker_headers
    )
    assert denied.status_code == 404
    assert denied.json()["code"] == 40401

    missing = await client.get(f"{CONVERSATIONS}/{uuid.uuid4()}/messages", headers=owner_headers)
    assert missing.status_code == 404
