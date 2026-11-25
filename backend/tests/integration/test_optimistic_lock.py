"""Integration tests: optimistic locking on tasks and execution runs."""

from __future__ import annotations

import asyncio
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.models.task import Task
from app.repositories.execution_run import ExecutionRunRepository
from app.repositories.task import TaskRepository
from app.repositories.user import UserRepository


async def _seed(session_factory: async_sessionmaker) -> tuple[uuid.UUID, uuid.UUID]:
    async with session_factory() as session:
        user = await UserRepository(session).create(
            email=f"{uuid.uuid4()}@example.com", password_hash="h", nickname=None
        )
        task = await TaskRepository(session).create(user_id=user.id, objective="o")
        run = await ExecutionRunRepository(session).create(
            task_id=task.id, run_number=1, thread_id=str(uuid.uuid4())
        )
        await session.commit()
        return task.id, run.id


async def test_task_optimistic_update_and_stale_rejection(
    session_factory: async_sessionmaker,
) -> None:
    task_id, _ = await _seed(session_factory)

    async with session_factory() as session:
        repo = TaskRepository(session)
        assert await repo.update_status_optimistic(
            task_id, new_status="running", expected_version=0
        )
        await session.commit()

    async with session_factory() as session:
        repo = TaskRepository(session)
        # Stale version 0 must be rejected now that version is 1.
        assert not await repo.update_status_optimistic(
            task_id, new_status="completed", expected_version=0
        )
        await session.commit()

    async with session_factory() as session:
        task = (await session.execute(select(Task))).scalar_one()
        assert task.status == "running"
        assert task.version == 1


async def test_concurrent_optimistic_updates_single_success(
    session_factory: async_sessionmaker,
) -> None:
    task_id, _ = await _seed(session_factory)

    async def try_update(status: str) -> bool:
        async with session_factory() as session:
            ok = await TaskRepository(session).update_status_optimistic(
                task_id, new_status=status, expected_version=0
            )
            await session.commit()
            return ok

    results = await asyncio.gather(try_update("running"), try_update("cancelled"))
    assert sum(1 for ok in results if ok) == 1

    async with session_factory() as session:
        task = (await session.execute(select(Task))).scalar_one()
        assert task.version == 1
