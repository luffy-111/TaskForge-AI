"""Real PostgreSQL admission, capacity and rollback tests (Batch 03-B-B)."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.admission import ADMISSION_LOCK_NAMESPACE, GLOBAL_TASK_ADMISSION_KEY
from app.core.config import Settings
from app.core.exceptions import (
    GlobalPendingLimitError,
    IdempotencyConflictError,
    ServiceUnavailableError,
    UserPendingLimitError,
)
from app.models.conversation import Conversation
from app.models.execution_run import ExecutionRun
from app.models.message import Message
from app.models.task import Task
from app.models.user import User
from app.repositories.conversation import ConversationRepository
from app.repositories.execution_run import ExecutionRunRepository
from app.repositories.user import UserRepository
from app.schemas.task import TaskCreate
from app.services.conversation import MAX_CONVERSATIONS_PER_USER, ConversationService
from app.services.message import MessageService
from app.services.task import TaskService
from tests.conftest import make_settings


async def _create_user(factory: async_sessionmaker[AsyncSession], email: str) -> uuid.UUID:
    async with factory() as session:
        user = await UserRepository(session).create(
            email=email, password_hash="not-used", nickname=None
        )
        await session.commit()
        return user.id


async def _create_task(
    factory: async_sessionmaker[AsyncSession],
    user_id: uuid.UUID,
    settings: Settings,
    *,
    objective: str = "objective",
    key: str | None = None,
    conversation_id: uuid.UUID | None = None,
) -> tuple[uuid.UUID, bool]:
    async with factory() as session:
        try:
            task, created = await TaskService(session, user_id, settings).create(
                TaskCreate(objective=objective, conversation_id=conversation_id), key
            )
            await session.commit()
            return task.id, created
        except BaseException:
            await session.rollback()
            raise


async def _count(
    factory: async_sessionmaker[AsyncSession],
    model: type[Any],
    *conditions: Any,
) -> int:
    async with factory() as session:
        return int(
            (
                await session.execute(select(func.count()).select_from(model).where(*conditions))
            ).scalar_one()
        )


async def _conversation(
    factory: async_sessionmaker[AsyncSession], user_id: uuid.UUID, title: str = "c"
) -> uuid.UUID:
    async with factory() as session:
        conversation = await ConversationRepository(session, user_id).create(title)
        await session.commit()
        return conversation.id


@pytest.mark.asyncio
async def test_single_user_pending_capacity_is_atomic(
    session_factory: async_sessionmaker[AsyncSession], migrated_db: str
) -> None:
    user_id = await _create_user(session_factory, "pending-single@example.com")
    settings = make_settings(migrated_db, max_user_pending_tasks=3, max_global_pending_tasks=100)
    results = await asyncio.gather(
        *[
            _create_task(session_factory, user_id, settings, objective=f"t-{index}")
            for index in range(8)
        ],
        return_exceptions=True,
    )
    successes = [result for result in results if isinstance(result, tuple) and result[1]]
    rejections = [result for result in results if isinstance(result, UserPendingLimitError)]
    assert len(successes) == 3
    assert len(rejections) == 5
    assert (
        await _count(session_factory, Task, Task.user_id == user_id, Task.status == "pending") == 3
    )
    assert await _count(session_factory, ExecutionRun) == 3


@pytest.mark.asyncio
async def test_global_pending_capacity_across_users_is_atomic(
    session_factory: async_sessionmaker[AsyncSession], migrated_db: str
) -> None:
    first = await _create_user(session_factory, "global-a@example.com")
    second = await _create_user(session_factory, "global-b@example.com")
    settings = make_settings(migrated_db, max_user_pending_tasks=5, max_global_pending_tasks=5)
    jobs = [
        _create_task(session_factory, first, settings, objective=f"a-{index}") for index in range(5)
    ] + [
        _create_task(session_factory, second, settings, objective=f"b-{index}")
        for index in range(5)
    ]
    results = await asyncio.gather(*jobs, return_exceptions=True)
    successes = [result for result in results if isinstance(result, tuple) and result[1]]
    rejections = [result for result in results if isinstance(result, GlobalPendingLimitError)]
    assert len(successes) == 5
    assert len(rejections) == 5
    assert await _count(session_factory, Task, Task.status == "pending") == 5
    assert await _count(session_factory, ExecutionRun) == 5


@pytest.mark.asyncio
async def test_concurrent_idempotent_replay_creates_one_task_run_and_message(
    session_factory: async_sessionmaker[AsyncSession], migrated_db: str
) -> None:
    user_id = await _create_user(session_factory, "idem-concurrent@example.com")
    conversation_id = await _conversation(session_factory, user_id)
    settings = make_settings(migrated_db, max_user_pending_tasks=10, max_global_pending_tasks=100)
    results = await asyncio.gather(
        *[
            _create_task(
                session_factory,
                user_id,
                settings,
                objective="same payload",
                key="same-key",
                conversation_id=conversation_id,
            )
            for _ in range(6)
        ],
        return_exceptions=True,
    )
    assert all(isinstance(result, tuple) for result in results)
    task_ids = {result[0] for result in results if isinstance(result, tuple)}
    created = [result[1] for result in results if isinstance(result, tuple)]
    assert len(task_ids) == 1
    assert sum(created) == 1
    assert await _count(session_factory, Task) == 1
    assert await _count(session_factory, ExecutionRun) == 1
    assert await _count(session_factory, Message, Message.role == "user") == 1


@pytest.mark.asyncio
async def test_idempotent_replay_bypasses_full_capacity_and_executing_limit(
    session_factory: async_sessionmaker[AsyncSession], migrated_db: str
) -> None:
    user_id = await _create_user(session_factory, "idem-full@example.com")
    settings = make_settings(migrated_db, max_user_pending_tasks=1, max_global_pending_tasks=100)
    task_id, created = await _create_task(
        session_factory, user_id, settings, objective="first", key="full-key"
    )
    assert created is True

    replay_id, replay_created = await _create_task(
        session_factory, user_id, settings, objective="first", key="full-key"
    )
    assert replay_id == task_id
    assert replay_created is False

    with pytest.raises(UserPendingLimitError):
        await _create_task(session_factory, user_id, settings, objective="second", key="new-key")

    # Make the user exceed the executing limit; the legal replay still succeeds.
    async with session_factory() as session:
        task = await session.get(Task, task_id)
        assert task is not None
        task.status = "running"
        for index in range(2):
            session.add(Task(user_id=user_id, objective=f"running-{index}", status="running"))
        await session.commit()

    again_id, again_created = await _create_task(
        session_factory, user_id, settings, objective="first", key="full-key"
    )
    assert again_id == task_id
    assert again_created is False


@pytest.mark.asyncio
async def test_idempotency_conflict_is_not_masked_by_capacity(
    session_factory: async_sessionmaker[AsyncSession], migrated_db: str
) -> None:
    user_id = await _create_user(session_factory, "idem-conflict@example.com")
    settings = make_settings(migrated_db, max_user_pending_tasks=1, max_global_pending_tasks=100)
    await _create_task(session_factory, user_id, settings, objective="first", key="conflict-key")
    with pytest.raises(IdempotencyConflictError):
        await _create_task(
            session_factory, user_id, settings, objective="different", key="conflict-key"
        )


@pytest.mark.asyncio
async def test_pending_capacity_released_when_task_leaves_pending(
    session_factory: async_sessionmaker[AsyncSession], migrated_db: str
) -> None:
    user_id = await _create_user(session_factory, "release@example.com")
    settings = make_settings(migrated_db, max_user_pending_tasks=1, max_global_pending_tasks=100)
    first_id, _ = await _create_task(session_factory, user_id, settings, objective="first")
    with pytest.raises(UserPendingLimitError):
        await _create_task(session_factory, user_id, settings, objective="second")

    async with session_factory() as session:
        task = await session.get(Task, first_id)
        assert task is not None
        task.status = "running"
        await session.commit()

    _, created = await _create_task(session_factory, user_id, settings, objective="second")
    assert created is True


@pytest.mark.asyncio
async def test_existing_over_limit_data_is_preserved_and_blocks_new_admission(
    session_factory: async_sessionmaker[AsyncSession], migrated_db: str
) -> None:
    user_id = await _create_user(session_factory, "over-limit@example.com")
    generous = make_settings(migrated_db, max_user_pending_tasks=10, max_global_pending_tasks=100)
    for index in range(3):
        await _create_task(session_factory, user_id, generous, objective=f"old-{index}")

    strict = make_settings(migrated_db, max_user_pending_tasks=2, max_global_pending_tasks=100)
    with pytest.raises(UserPendingLimitError):
        await _create_task(session_factory, user_id, strict, objective="new")
    assert (
        await _count(session_factory, Task, Task.user_id == user_id, Task.status == "pending") == 3
    )


@pytest.mark.asyncio
async def test_task_run_message_rollback_on_run_failure(
    session_factory: async_sessionmaker[AsyncSession],
    migrated_db: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = await _create_user(session_factory, "rollback-run@example.com")
    conversation_id = await _conversation(session_factory, user_id)
    settings = make_settings(migrated_db)

    async def explode(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("run create failed")

    monkeypatch.setattr(ExecutionRunRepository, "create_initial", explode)
    async with session_factory() as session:
        with pytest.raises(RuntimeError):
            await TaskService(session, user_id, settings).create(
                TaskCreate(objective="rollback", conversation_id=conversation_id), None
            )
        await session.rollback()

    assert await _count(session_factory, Task) == 0
    assert await _count(session_factory, ExecutionRun) == 0
    assert await _count(session_factory, Message) == 0


@pytest.mark.asyncio
async def test_task_run_message_rollback_on_message_failure(
    session_factory: async_sessionmaker[AsyncSession],
    migrated_db: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = await _create_user(session_factory, "rollback-message@example.com")
    conversation_id = await _conversation(session_factory, user_id)
    settings = make_settings(migrated_db)

    async def explode(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("message create failed")

    monkeypatch.setattr(MessageService, "create_message", explode)
    async with session_factory() as session:
        with pytest.raises(RuntimeError):
            await TaskService(session, user_id, settings).create(
                TaskCreate(objective="rollback", conversation_id=conversation_id), None
            )
        await session.rollback()

    assert await _count(session_factory, Task) == 0
    assert await _count(session_factory, ExecutionRun) == 0
    assert await _count(session_factory, Message) == 0


@pytest.mark.asyncio
async def test_admission_lock_timeout_maps_to_503_and_releases_cleanly(
    session_factory: async_sessionmaker[AsyncSession], migrated_db: str
) -> None:
    user_id = await _create_user(session_factory, "lock-timeout@example.com")
    settings = make_settings(
        migrated_db,
        max_user_pending_tasks=10,
        max_global_pending_tasks=100,
        task_admission_lock_timeout_seconds=0.1,
    )
    async with session_factory() as holder:
        await holder.execute(
            text("SELECT pg_advisory_xact_lock(:namespace, :key)").bindparams(
                namespace=ADMISSION_LOCK_NAMESPACE, key=GLOBAL_TASK_ADMISSION_KEY
            )
        )
        with pytest.raises(ServiceUnavailableError) as excinfo:
            await _create_task(session_factory, user_id, settings, objective="blocked")
        assert excinfo.value.status_code == 503
        assert excinfo.value.code == 50301
        await holder.rollback()

    _, created = await _create_task(session_factory, user_id, settings, objective="after")
    assert created is True


@pytest.mark.asyncio
async def test_user_row_lock_timeout_also_maps_to_503(
    session_factory: async_sessionmaker[AsyncSession], migrated_db: str
) -> None:
    user_id = await _create_user(session_factory, "user-lock-timeout@example.com")
    settings = make_settings(
        migrated_db,
        max_user_pending_tasks=10,
        max_global_pending_tasks=100,
        task_admission_lock_timeout_seconds=0.1,
    )
    async with session_factory() as holder:
        await holder.execute(select(User.id).where(User.id == user_id).with_for_update())
        with pytest.raises(ServiceUnavailableError) as excinfo:
            await _create_task(session_factory, user_id, settings, objective="blocked")
        assert excinfo.value.code == 50301
        await holder.rollback()

    assert await _count(session_factory, Task) == 0


@pytest.mark.asyncio
async def test_conversation_capacity_is_atomic_per_user(
    session_factory: async_sessionmaker[AsyncSession], migrated_db: str
) -> None:
    user_id = await _create_user(session_factory, "conversation-cap@example.com")
    other_id = await _create_user(session_factory, "conversation-other@example.com")
    async with session_factory() as session:
        session.add_all(
            [
                Conversation(user_id=user_id, title=f"existing-{index}")
                for index in range(MAX_CONVERSATIONS_PER_USER - 5)
            ]
        )
        await session.commit()

    async def create_conversation(owner: uuid.UUID, title: str) -> bool:
        async with session_factory() as session:
            try:
                await ConversationService(session, owner).create(title)
                await session.commit()
                return True
            except Exception:
                await session.rollback()
                return False

    results = await asyncio.gather(
        *[create_conversation(user_id, f"new-{index}") for index in range(10)]
    )
    assert sum(results) == 5
    assert (
        await _count(session_factory, Conversation, Conversation.user_id == user_id)
        == MAX_CONVERSATIONS_PER_USER
    )
    assert await create_conversation(other_id, "other") is True
    assert await _count(session_factory, Conversation, Conversation.user_id == other_id) == 1


@pytest.mark.asyncio
async def test_dispatcher_claim_does_not_require_global_admission_lock(
    session_factory: async_sessionmaker[AsyncSession], migrated_db: str
) -> None:
    user_id = await _create_user(session_factory, "dispatcher@example.com")
    settings = make_settings(migrated_db)
    await _create_task(session_factory, user_id, settings, objective="claimable")

    async with session_factory() as holder:
        await holder.execute(
            text("SELECT pg_advisory_xact_lock(:namespace, :key)").bindparams(
                namespace=ADMISSION_LOCK_NAMESPACE, key=GLOBAL_TASK_ADMISSION_KEY
            )
        )
        async with session_factory() as claimer:
            claimed = await asyncio.wait_for(
                ExecutionRunRepository(claimer, user_id).claim_next_pending(
                    owner="test-owner", ttl_seconds=60, max_user_concurrent=3
                ),
                timeout=2.0,
            )
            assert claimed is not None
            await claimer.commit()
        await holder.rollback()
