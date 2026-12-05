"""Task admission and pending-capacity HTTP contract tests (Batch 03-B-B)."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.admission import ADMISSION_LOCK_NAMESPACE, GLOBAL_TASK_ADMISSION_KEY
from app.core.config import Settings
from app.models.execution_run import ExecutionRun
from app.models.task import Task
from tests.conftest import make_settings

TASKS = "/api/v1/tasks"


@pytest_asyncio.fixture
async def limited_settings(
    migrated_db: str,
    checkpoint_ready: str,
    clean_db: None,
    request: pytest.FixtureRequest,
) -> Settings:
    overrides: dict[str, object] = {
        "max_user_pending_tasks": 2,
        "max_global_pending_tasks": 3,
    }
    overrides.update(getattr(request, "param", {}))
    return make_settings(migrated_db, **overrides)


@pytest_asyncio.fixture
async def limited_client(limited_settings: Settings) -> AsyncIterator[AsyncClient]:
    from app.main import create_app

    app = create_app(limited_settings)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            yield ac


async def _auth(client: AsyncClient) -> tuple[dict[str, str], uuid.UUID]:
    email = f"admission-{uuid.uuid4().hex[:8]}@example.com"
    register = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "Password123", "nickname": "u"},
    )
    assert register.status_code == 201, register.text
    login = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": "Password123"}
    )
    assert login.status_code == 200, login.text
    data = login.json()["data"]
    return {"Authorization": f"Bearer {data['access_token']}"}, uuid.UUID(data["user"]["id"])


async def _post_task(
    client: AsyncClient,
    headers: dict[str, str],
    *,
    objective: str = "分析任务",
    key: str | None = None,
) -> tuple[int, dict[str, object]]:
    extra = {"Idempotency-Key": key} if key is not None else {}
    response = await client.post(TASKS, json={"objective": objective}, headers={**headers, **extra})
    return response.status_code, response.json()


async def _task_count(session_factory: async_sessionmaker[AsyncSession]) -> int:
    async with session_factory() as session:
        return int((await session.execute(select(func.count()).select_from(Task))).scalar_one())


async def test_create_task_returns_201_with_pending_run(
    limited_client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    headers, _ = await _auth(limited_client)
    status, body = await _post_task(limited_client, headers)
    assert status == 201
    assert body["data"]["status"] == "pending"  # type: ignore[index]
    assert await _task_count(session_factory) == 1


async def test_user_pending_limit_returns_42903_without_new_writes(
    limited_client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    headers, _ = await _auth(limited_client)
    assert (await _post_task(limited_client, headers, objective="one"))[0] == 201
    assert (await _post_task(limited_client, headers, objective="two"))[0] == 201

    status, body = await _post_task(limited_client, headers, objective="three")
    assert status == 429
    assert body["code"] == 42903
    assert await _task_count(session_factory) == 2
    async with session_factory() as session:
        runs = int(
            (await session.execute(select(func.count()).select_from(ExecutionRun))).scalar_one()
        )
    assert runs == 2


async def test_global_pending_limit_returns_42904(
    limited_client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    first, _ = await _auth(limited_client)
    assert (await _post_task(limited_client, first, objective="a1"))[0] == 201
    assert (await _post_task(limited_client, first, objective="a2"))[0] == 201
    second, _ = await _auth(limited_client)
    assert (await _post_task(limited_client, second, objective="b1"))[0] == 201

    third, _ = await _auth(limited_client)
    status, body = await _post_task(limited_client, third, objective="c1")
    assert status == 429
    assert body["code"] == 42904
    assert await _task_count(session_factory) == 3


async def test_idempotent_replay_returns_same_task_without_new_writes(
    limited_client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    headers, _ = await _auth(limited_client)
    first_status, first = await _post_task(limited_client, headers, key="replay-key")
    replay_status, replay = await _post_task(limited_client, headers, key="replay-key")
    assert first_status == 201
    assert replay_status == 201
    assert first["data"]["id"] == replay["data"]["id"]  # type: ignore[index]
    assert await _task_count(session_factory) == 1


async def test_idempotency_conflict_returns_40904(
    limited_client: AsyncClient,
) -> None:
    headers, _ = await _auth(limited_client)
    assert (await _post_task(limited_client, headers, objective="first", key="conflict"))[0] == 201
    status, body = await _post_task(limited_client, headers, objective="different", key="conflict")
    assert status == 409
    assert body["code"] == 40904


async def test_executing_limit_returns_42902_before_pending_checks(
    limited_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    headers, user_id = await _auth(limited_client)
    async with session_factory() as session:
        session.add_all(
            [Task(user_id=user_id, objective=f"running-{i}", status="running") for i in range(3)]
        )
        await session.commit()

    status, body = await _post_task(limited_client, headers)
    assert status == 429
    assert body["code"] == 42902


@pytest.mark.parametrize(
    "limited_settings", [{"task_admission_lock_timeout_seconds": 0.1}], indirect=True
)
async def test_admission_lock_timeout_returns_50301_without_writes(
    limited_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    headers, _ = await _auth(limited_client)
    async with session_factory() as holder:
        await holder.execute(
            text("SELECT pg_advisory_xact_lock(:namespace, :key)").bindparams(
                namespace=ADMISSION_LOCK_NAMESPACE, key=GLOBAL_TASK_ADMISSION_KEY
            )
        )
        status, body = await _post_task(limited_client, headers)
        assert status == 503
        assert body["code"] == 50301
        await holder.rollback()

    assert await _task_count(session_factory) == 0

    retry_status, _ = await _post_task(limited_client, headers)
    assert retry_status == 201
