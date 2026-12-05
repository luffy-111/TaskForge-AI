"""API-level request body protection and TaskCreate.config tests (Batch 03-B-A1)."""

from __future__ import annotations

import json
import uuid

from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.models.execution_run import ExecutionRun
from app.models.task import Task

TASKS = "/api/v1/tasks"


async def _auth(client: AsyncClient) -> dict[str, str]:
    email = f"body-{uuid.uuid4().hex[:8]}@example.com"
    register = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "Password123", "nickname": "u"},
    )
    assert register.status_code == 201
    login = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": "Password123"}
    )
    assert login.status_code == 200
    return {"Authorization": f"Bearer {login.json()['data']['access_token']}"}


async def _task_count(session_factory: async_sessionmaker) -> tuple[int, int]:
    async with session_factory() as session:
        tasks = (await session.execute(select(func.count()).select_from(Task))).scalar_one()
        runs = (await session.execute(select(func.count()).select_from(ExecutionRun))).scalar_one()
    return int(tasks), int(runs)


async def _chunks(data: bytes, size: int = 64 * 1024):
    for start in range(0, len(data), size):
        yield data[start : start + size]


async def test_oversized_task_body_is_rejected_without_writes(
    client: AsyncClient, session_factory: async_sessionmaker
) -> None:
    headers = await _auth(client)
    response = await client.post(
        TASKS,
        content=b"x" * (1024 * 1024 + 1),
        headers={**headers, "Content-Type": "application/json"},
    )
    assert response.status_code == 413
    assert response.json()["code"] == 41301
    assert await _task_count(session_factory) == (0, 0)


async def test_chunked_task_body_over_limit_returns_413_without_writes(
    client: AsyncClient, session_factory: async_sessionmaker
) -> None:
    headers = await _auth(client)
    response = await client.post(
        TASKS,
        content=_chunks(b"x" * (1024 * 1024 + 1)),
        headers={**headers, "Content-Type": "application/json"},
    )
    assert response.status_code == 413
    assert response.json()["code"] == 41301
    assert await _task_count(session_factory) == (0, 0)


async def test_chunked_task_body_at_normal_size_is_created(
    client: AsyncClient, session_factory: async_sessionmaker
) -> None:
    headers = await _auth(client)
    payload = json.dumps({"objective": "chunked task", "config": {"max_tokens": 1000}}).encode()
    response = await client.post(
        TASKS,
        content=_chunks(payload, size=7),
        headers={**headers, "Content-Type": "application/json"},
    )
    assert response.status_code == 201
    assert response.json()["data"]["status"] == "pending"
    assert await _task_count(session_factory) == (1, 1)


async def test_oversized_auth_body_is_rejected(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/login",
        content=b"x" * (16 * 1024 + 1),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413
    assert response.json()["code"] == 41301


async def test_oversized_conversation_body_is_rejected(
    client: AsyncClient, session_factory: async_sessionmaker
) -> None:
    headers = await _auth(client)
    response = await client.post(
        "/api/v1/conversations",
        content=b"x" * (8 * 1024 + 1),
        headers={**headers, "Content-Type": "application/json"},
    )
    assert response.status_code == 413
    assert response.json()["code"] == 41301


async def test_oversized_approval_decision_body_is_rejected(client: AsyncClient) -> None:
    headers = await _auth(client)
    approval_id = uuid.uuid4()
    response = await client.post(
        f"/api/v1/approvals/{approval_id}/approve",
        content=b"x" * (8 * 1024 + 1),
        headers={**headers, "Content-Type": "application/json"},
    )
    assert response.status_code == 413
    assert response.json()["code"] == 41301


async def test_unknown_route_uses_default_limit(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/does-not-exist",
        content=b"x" * (64 * 1024 + 1),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413
    assert response.json()["code"] == 41301


async def test_task_trailing_slash_cannot_bypass_task_limit(client: AsyncClient) -> None:
    headers = await _auth(client)
    response = await client.post(
        f"{TASKS}/",
        content=b"x" * (1024 * 1024 + 1),
        headers={**headers, "Content-Type": "application/json"},
    )
    assert response.status_code == 413
    assert response.json()["code"] == 41301


async def test_task_config_serialized_size_limit(
    client: AsyncClient, session_factory: async_sessionmaker
) -> None:
    headers = await _auth(client)
    response = await client.post(
        TASKS,
        json={"objective": "x", "config": {"blob": "x" * 70_000}},
        headers=headers,
    )
    assert response.status_code == 422
    assert response.json()["code"] == 42201
    assert await _task_count(session_factory) == (0, 0)


async def test_task_config_depth_limit(
    client: AsyncClient, session_factory: async_sessionmaker
) -> None:
    headers = await _auth(client)
    config: dict[str, object] = {"leaf": 1}
    for _ in range(10):
        config = {"nested": config}
    response = await client.post(
        TASKS,
        json={"objective": "x", "config": config},
        headers=headers,
    )
    assert response.status_code == 422
    assert await _task_count(session_factory) == (0, 0)


async def test_task_config_array_limit(
    client: AsyncClient, session_factory: async_sessionmaker
) -> None:
    headers = await _auth(client)
    response = await client.post(
        TASKS,
        json={"objective": "x", "config": {"values": list(range(101))}},
        headers=headers,
    )
    assert response.status_code == 422
    assert await _task_count(session_factory) == (0, 0)


async def test_task_config_object_key_limit(
    client: AsyncClient, session_factory: async_sessionmaker
) -> None:
    headers = await _auth(client)
    response = await client.post(
        TASKS,
        json={"objective": "x", "config": {f"k{index}": index for index in range(201)}},
        headers=headers,
    )
    assert response.status_code == 422
    assert await _task_count(session_factory) == (0, 0)


async def test_task_config_string_limit(
    client: AsyncClient, session_factory: async_sessionmaker
) -> None:
    headers = await _auth(client)
    response = await client.post(
        TASKS,
        json={"objective": "x", "config": {"value": "x" * 16_385}},
        headers=headers,
    )
    assert response.status_code == 422
    assert await _task_count(session_factory) == (0, 0)


async def test_task_config_rejects_nan(
    client: AsyncClient, session_factory: async_sessionmaker
) -> None:
    headers = await _auth(client)
    response = await client.post(
        TASKS,
        content='{"objective":"x","config":{"value":NaN}}',
        headers={**headers, "Content-Type": "application/json"},
    )
    assert response.status_code == 422
    assert await _task_count(session_factory) == (0, 0)


async def test_deeply_nested_json_does_not_return_500(
    client: AsyncClient, session_factory: async_sessionmaker
) -> None:
    headers = await _auth(client)
    body = b"[" * 5000 + b"]" * 5000
    response = await client.post(
        TASKS,
        content=body,
        headers={**headers, "Content-Type": "application/json"},
    )
    assert response.status_code == 400
    assert response.json()["code"] == 40001
    assert await _task_count(session_factory) == (0, 0)


async def test_invalid_utf8_json_does_not_return_500(
    client: AsyncClient, session_factory: async_sessionmaker
) -> None:
    headers = await _auth(client)
    response = await client.post(
        TASKS,
        content=b'{"objective":"\xff"}',
        headers={**headers, "Content-Type": "application/json"},
    )
    assert response.status_code == 400
    assert response.json()["code"] == 40001
    assert await _task_count(session_factory) == (0, 0)


async def test_normal_task_with_valid_config_still_works(
    client: AsyncClient, session_factory: async_sessionmaker
) -> None:
    headers = await _auth(client)
    response = await client.post(
        TASKS,
        json={"objective": "valid", "config": {"max_tokens": 1000, "nested": {"ok": True}}},
        headers=headers,
    )
    assert response.status_code == 201
    assert response.json()["data"]["status"] == "pending"
    assert await _task_count(session_factory) == (1, 1)
