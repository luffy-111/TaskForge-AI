"""任务创建、查询、取消与并发一致性的集成测试。"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.exceptions import InvalidStateError, NotFoundError
from app.models.execution_run import ExecutionRun
from app.models.task import Task
from app.repositories.user import UserRepository
from app.schemas.task import TaskCreate
from app.services.conversation import ConversationService
from app.services.task import TaskService


async def _create_user(session_factory: async_sessionmaker) -> uuid.UUID:
    async with session_factory() as session:
        user = await UserRepository(session).create(
            email=f"{uuid.uuid4()}@example.com", password_hash="h", nickname=None
        )
        await session.commit()
        return user.id


async def test_create_task_creates_one_pending_execution_run(
    session_factory: async_sessionmaker,
) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        task, created = await TaskService(session, user_id).create(
            TaskCreate(objective="分析销售数据"), None
        )
        await session.commit()
        task_id = task.id
        assert created is True

    async with session_factory() as session:
        stored = await session.get(Task, task_id)
        assert stored is not None
        assert stored.status == "pending"
        assert stored.objective == "分析销售数据"
        assert stored.started_at is None and stored.completed_at is None
        runs = (await session.execute(select(ExecutionRun))).scalars().all()
        # Phase 02 Batch 01 creates the initial pending Run atomically with Task.
        # It does not run the graph; execution starts only in later batches.
        assert len(runs) == 1
        assert runs[0].task_id == task_id
        assert runs[0].status == "pending"
        assert runs[0].run_number == 1
        assert runs[0].thread_id == f"tf-{task_id}-{runs[0].id}"


async def test_create_task_with_owned_conversation(
    session_factory: async_sessionmaker,
) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        conversation = await ConversationService(session, user_id).create("ctx")
        await session.commit()
        conversation_id = conversation.id

    async with session_factory() as session:
        task, _ = await TaskService(session, user_id).create(
            TaskCreate(
                objective="总结会话",
                conversation_id=conversation_id,
                attachment_ids=[uuid.uuid4()],
                config={"max_tokens": 1000},
            ),
            None,
        )
        await session.commit()
        assert task.conversation_id == conversation_id
        assert task.config is not None
        assert task.config["max_tokens"] == 1000
        assert len(task.config["attachment_ids"]) == 1  # type: ignore[arg-type]


async def test_create_task_with_foreign_conversation_rejected(
    session_factory: async_sessionmaker,
) -> None:
    owner_id = await _create_user(session_factory)
    attacker_id = await _create_user(session_factory)
    async with session_factory() as session:
        conversation = await ConversationService(session, owner_id).create("owner")
        await session.commit()
        conversation_id = conversation.id

    async with session_factory() as session:
        with pytest.raises(NotFoundError):
            await TaskService(session, attacker_id).create(
                TaskCreate(objective="steal", conversation_id=conversation_id), None
            )


async def test_list_tasks_filter_and_pagination(
    session_factory: async_sessionmaker,
) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        service = TaskService(session, user_id)
        for index in range(5):
            await service.create(TaskCreate(objective=f"task-{index}"), None)
        await session.commit()

    async with session_factory() as session:
        page1, total = await TaskService(session, user_id).list_page(
            status=None, page=1, page_size=2
        )
        pending, pending_total = await TaskService(session, user_id).list_page(
            status="pending", page=1, page_size=10
        )
        completed, completed_total = await TaskService(session, user_id).list_page(
            status="completed", page=1, page_size=10
        )
    assert total == 5 and len(page1) == 2
    assert pending_total == 5 and completed_total == 0 and completed == []


async def test_task_detail_isolation(session_factory: async_sessionmaker) -> None:
    owner_id = await _create_user(session_factory)
    other_id = await _create_user(session_factory)
    async with session_factory() as session:
        task, _ = await TaskService(session, owner_id).create(TaskCreate(objective="private"), None)
        await session.commit()
        task_id = task.id

    async with session_factory() as session:
        with pytest.raises(NotFoundError):
            await TaskService(session, other_id).get(task_id)


async def test_cancel_pending_then_repeat(session_factory: async_sessionmaker) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        task, _ = await TaskService(session, user_id).create(
            TaskCreate(objective="cancel me"), None
        )
        await session.commit()
        task_id = task.id

    async with session_factory() as session:
        cancelled = await TaskService(session, user_id).cancel(task_id)
        await session.commit()
        assert cancelled.status == "cancelled"
        assert cancelled.completed_at is not None

    async with session_factory() as session:
        with pytest.raises(InvalidStateError):
            await TaskService(session, user_id).cancel(task_id)


async def test_cancel_invalid_state_rejected(session_factory: async_sessionmaker) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        task, _ = await TaskService(session, user_id).create(
            TaskCreate(objective="already done"), None
        )
        await session.commit()
        task_id = task.id

    async with session_factory() as session:
        await session.execute(update(Task).where(Task.id == task_id).values(status="completed"))
        await session.commit()

    async with session_factory() as session:
        with pytest.raises(InvalidStateError):
            await TaskService(session, user_id).cancel(task_id)


async def test_cancel_nonexistent(session_factory: async_sessionmaker) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        with pytest.raises(NotFoundError):
            await TaskService(session, user_id).cancel(uuid.uuid4())


async def test_cross_user_cancel_rejected(session_factory: async_sessionmaker) -> None:
    owner_id = await _create_user(session_factory)
    attacker_id = await _create_user(session_factory)
    async with session_factory() as session:
        task, _ = await TaskService(session, owner_id).create(TaskCreate(objective="mine"), None)
        await session.commit()
        task_id = task.id

    async with session_factory() as session:
        with pytest.raises(NotFoundError):
            await TaskService(session, attacker_id).cancel(task_id)
    async with session_factory() as session:
        stored = await session.get(Task, task_id)
        assert stored is not None and stored.status == "pending"


async def test_concurrent_cancel_single_winner(session_factory: async_sessionmaker) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        task, _ = await TaskService(session, user_id).create(TaskCreate(objective="race"), None)
        await session.commit()
        task_id = task.id

    async def attempt() -> str:
        async with session_factory() as session:
            try:
                result = await TaskService(session, user_id).cancel(task_id)
                await session.commit()
                return result.status
            except InvalidStateError:
                await session.rollback()
                return "rejected"

    outcomes = await asyncio.gather(attempt(), attempt())
    assert sorted(outcomes) == ["cancelled", "rejected"]


async def test_idempotent_create_sequential(session_factory: async_sessionmaker) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        first, created_first = await TaskService(session, user_id).create(
            TaskCreate(objective="same"), "key-1"
        )
        await session.commit()
        first_id = first.id
    async with session_factory() as session:
        second, created_second = await TaskService(session, user_id).create(
            TaskCreate(objective="same"), "key-1"
        )
        await session.commit()
        assert second.id == first_id
    assert created_first is True and created_second is False


async def test_idempotent_create_concurrent(session_factory: async_sessionmaker) -> None:
    user_id = await _create_user(session_factory)

    async def create() -> uuid.UUID:
        async with session_factory() as session:
            task, _ = await TaskService(session, user_id).create(
                TaskCreate(objective="concurrent same"), "key-2"
            )
            await session.commit()
            return task.id

    ids = await asyncio.gather(*[create() for _ in range(3)])
    assert len(set(ids)) == 1
    async with session_factory() as session:
        count = (
            await session.execute(
                select(func.count()).select_from(Task).where(Task.idempotency_key == "key-2")
            )
        ).scalar_one()
    assert count == 1
