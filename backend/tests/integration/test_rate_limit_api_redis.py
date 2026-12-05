"""Opt-in real FastAPI + real Redis rate-limit sampling tests (A2-IT).

These tests exercise the full application chain (middleware, auth dependency,
Router) against the dedicated loopback test Redis. They are skipped unless
TASKFORGE_TEST_REDIS_URL and TASKFORGE_TEST_REDIS_ALLOW=1 are set.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import Settings
from app.main import create_app
from app.models.task import Task
from tests.conftest import make_settings
from tests.integration._rate_limit_redis_support import (
    cleanup_prefix,
    redis_test_available,
    resolve_redis_url,
    unique_prefix,
)

pytestmark = pytest.mark.skipif(
    not redis_test_available(),
    reason="real Redis integration requires TASKFORGE_TEST_REDIS_URL and ALLOW=1",
)

TASKS = "/api/v1/tasks"


@pytest_asyncio.fixture
async def redis_prefix() -> AsyncIterator[str]:
    prefix = unique_prefix()
    try:
        yield prefix
    finally:
        await cleanup_prefix(resolve_redis_url(), prefix)


@pytest_asyncio.fixture
async def build_app(
    migrated_db: str, checkpoint_ready: str, clean_db: None, redis_prefix: str
) -> Callable[..., object]:
    url = resolve_redis_url()

    def build(**overrides: object) -> object:
        settings: Settings = make_settings(
            migrated_db,
            rate_limit_enabled=True,
            redis_url=url,
            rate_limit_key_prefix=redis_prefix,
            **overrides,
        )
        return create_app(settings)

    return build


async def _auth(client: AsyncClient, name: str) -> dict[str, str]:
    email = f"realrl-{name}-{uuid.uuid4().hex[:8]}@example.com"
    register = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "Password123", "nickname": name},
    )
    assert register.status_code == 201, register.text
    login = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": "Password123"}
    )
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['data']['access_token']}"}


async def _task_count(session_factory: async_sessionmaker) -> int:
    async with session_factory() as session:
        return int((await session.execute(select(func.count()).select_from(Task))).scalar_one())


@pytest.mark.asyncio
async def test_login_ip_limit_with_real_redis(build_app: Callable[..., object]) -> None:
    app = build_app(rate_limit_login_per_minute=2)
    async with app.router.lifespan_context(app):  # type: ignore[attr-defined]
        transport = ASGITransport(app=app)  # type: ignore[arg-type]
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            responses = [
                await client.post(
                    "/api/v1/auth/login",
                    json={"email": "absent@example.com", "password": "Password123"},
                )
                for _ in range(3)
            ]
    assert [response.status_code for response in responses[:2]] == [401, 401]
    rejected = responses[2]
    assert rejected.status_code == 429
    assert rejected.json()["code"] == 42901
    assert rejected.headers["x-ratelimit-limit"] == "2"
    assert rejected.headers["x-ratelimit-remaining"] == "0"
    assert int(rejected.headers["retry-after"]) >= 1


@pytest.mark.asyncio
async def test_task_create_limit_two_users_and_no_write_on_rejection(
    build_app: Callable[..., object],
    session_factory: async_sessionmaker,
) -> None:
    app = build_app(rate_limit_task_create_per_minute=1)
    async with app.router.lifespan_context(app):  # type: ignore[attr-defined]
        transport = ASGITransport(app=app)  # type: ignore[arg-type]
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            headers_a = await _auth(client, "a")
            headers_b = await _auth(client, "b")

            first = await client.post(TASKS, json={"objective": "user a"}, headers=headers_a)
            assert first.status_code == 201
            rejected = await client.post(TASKS, json={"objective": "user a"}, headers=headers_a)
            assert rejected.status_code == 429
            assert rejected.json()["code"] == 42901
            assert rejected.headers["x-ratelimit-limit"] == "1"
            assert await _task_count(session_factory) == 1

            created_b = await client.post(TASKS, json={"objective": "user b"}, headers=headers_b)
            assert created_b.status_code == 201
            assert await _task_count(session_factory) == 2


@pytest.mark.asyncio
async def test_run_query_is_not_preempted_by_default_user_policy(
    build_app: Callable[..., object],
) -> None:
    app = build_app(
        rate_limit_user_default_per_minute=1,
        rate_limit_run_query_per_minute=120,
    )
    async with app.router.lifespan_context(app):  # type: ignore[attr-defined]
        transport = ASGITransport(app=app)  # type: ignore[arg-type]
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            headers = await _auth(client, "run")
            for _ in range(2):
                response = await client.get(
                    f"/api/v1/runs/{uuid.uuid4()}",
                    headers=headers,
                )
                assert response.status_code == 404
                assert response.headers["x-ratelimit-limit"] == "120"
