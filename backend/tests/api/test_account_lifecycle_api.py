"""API-level checks that disable/enable invalidate existing tokens."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.account_lifecycle import AccountLifecycleJob
from app.services.account_lifecycle import AccountLifecycleService

REGISTER = "/api/v1/auth/register"
LOGIN = "/api/v1/auth/login"
REFRESH = "/api/v1/auth/refresh"
TASKS = "/api/v1/tasks"


async def _register_and_login(client: AsyncClient) -> dict[str, object]:
    response = await client.post(
        REGISTER,
        json={"email": "lifecycle@example.com", "password": "Password123", "nickname": "L"},
    )
    assert response.status_code == 201
    login = await client.post(
        LOGIN, json={"email": "lifecycle@example.com", "password": "Password123"}
    )
    assert login.status_code == 200
    return login.json()["data"]  # type: ignore[no-any-return]


async def _disable(factory: async_sessionmaker[AsyncSession], user_id: uuid.UUID) -> None:
    async with factory() as session:
        await AccountLifecycleService(session).disable_user(
            user_id, actor_id="operator", reason="api test"
        )
        await session.commit()


async def _complete_jobs(factory: async_sessionmaker[AsyncSession], user_id: uuid.UUID) -> None:
    async with factory() as session:
        jobs = list(
            (
                await session.execute(
                    select(AccountLifecycleJob).where(
                        AccountLifecycleJob.user_id == user_id,
                        AccountLifecycleJob.status == "pending",
                    )
                )
            )
            .scalars()
            .all()
        )
        for job in jobs:
            job.status = "completed"
            job.completed_at = datetime.now(UTC)
        await session.commit()


async def _enable(factory: async_sessionmaker[AsyncSession], user_id: uuid.UUID) -> None:
    async with factory() as session:
        await AccountLifecycleService(session).enable_user(
            user_id, actor_id="operator", reason="api test"
        )
        await session.commit()


async def test_disable_invalidates_access_and_refresh_tokens(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    data = await _register_and_login(client)
    user_id = uuid.UUID(str(data["user"]["id"]))
    headers = {"Authorization": f"Bearer {data['access_token']}"}

    await _disable(session_factory, user_id)

    access = await client.get(TASKS, headers=headers)
    assert access.status_code == 401
    assert access.json()["code"] == 40103

    refreshed = await client.post(REFRESH, json={"refresh_token": data["refresh_token"]})
    assert refreshed.status_code == 401

    login = await client.post(
        LOGIN, json={"email": "lifecycle@example.com", "password": "Password123"}
    )
    assert login.status_code == 401
    assert login.json()["code"] == 40106


async def test_enable_does_not_resurrect_old_tokens_and_allows_new_login(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    data = await _register_and_login(client)
    user_id = uuid.UUID(str(data["user"]["id"]))
    headers = {"Authorization": f"Bearer {data['access_token']}"}

    await _disable(session_factory, user_id)
    await _complete_jobs(session_factory, user_id)
    await _enable(session_factory, user_id)

    old_access = await client.get(TASKS, headers=headers)
    assert old_access.status_code == 401
    assert old_access.json()["code"] == 40103

    old_refresh = await client.post(REFRESH, json={"refresh_token": data["refresh_token"]})
    assert old_refresh.status_code == 401

    login = await client.post(
        LOGIN, json={"email": "lifecycle@example.com", "password": "Password123"}
    )
    assert login.status_code == 200
    new_headers = {"Authorization": f"Bearer {login.json()['data']['access_token']}"}
    assert (await client.get(TASKS, headers=new_headers)).status_code == 200
