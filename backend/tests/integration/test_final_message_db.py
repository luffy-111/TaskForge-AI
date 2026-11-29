"""最终 assistant Message 持久化、原子性、幂等与 COMMIT 歧义验收。"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest_asyncio
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.agent.checkpoint import CheckpointManager
from app.agent.manager import ExecutionContext
from app.core.config import Settings
from app.core.exceptions import InvalidStateError
from app.models.conversation import Conversation
from app.models.execution_run import ExecutionRun
from app.models.message import Message
from app.models.task import Task
from app.models.task_event import TaskEvent
from app.repositories.execution_run import (
    ClaimedRun,
    ExecutionRunRepository,
)
from app.repositories.user import UserRepository
from app.services.finalization import FinalizationService
from app.services.message_bridge import final_message_id
from app.services.run import RunStateService
from app.services.task import TaskService
from tests.conftest import make_settings
from tests.integration.test_agent_graph_db import (
    RunFixture,
    _create_run,
    _handler,
    _plan_payload,
    _response,
    _step_payload,
)


class _FaultSession(AsyncSession):
    fault: str = "none"

    async def commit(self) -> None:
        if _FaultSession.fault == "before":
            raise ConnectionError("injected failure before PostgreSQL COMMIT")
        await super().commit()
        if _FaultSession.fault == "after":
            raise ConnectionError("injected failure after PostgreSQL COMMIT")


class _UnavailableFactory:
    """模拟 COMMIT 结果不明确后数据库暂时不可达。"""

    def __call__(self) -> Any:
        raise ConnectionError("database temporarily unavailable")


@pytest_asyncio.fixture
def graph_settings(migrated_db: str) -> Settings:
    return make_settings(
        migrated_db,
        checkpoint_pool_min_size=1,
        checkpoint_pool_max_size=4,
        checkpoint_lock_timeout_seconds=2,
        checkpoint_statement_timeout_seconds=10,
    )


@pytest_asyncio.fixture
async def checkpoint_manager(
    graph_settings: Settings,
    checkpoint_ready: str,
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[CheckpointManager]:
    manager = CheckpointManager(graph_settings)
    await manager.start()
    try:
        yield manager
    finally:
        await manager.close()


@pytest_asyncio.fixture
async def fault_engine(migrated_db: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(migrated_db, pool_size=2, max_overflow=2)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def fault_factory(
    fault_engine: AsyncEngine,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    _FaultSession.fault = "none"
    yield async_sessionmaker(fault_engine, expire_on_commit=False, class_=_FaultSession)
    _FaultSession.fault = "none"


async def _attach_conversation(
    session_factory: async_sessionmaker[AsyncSession], *, user_id: uuid.UUID, task_id: uuid.UUID
) -> uuid.UUID:
    async with session_factory() as session:
        conversation = Conversation(user_id=user_id, title="最终消息验收")
        session.add(conversation)
        await session.flush()
        task = await session.get(Task, task_id)
        assert task is not None
        task.conversation_id = conversation.id
        await session.commit()
        return conversation.id


async def _assistant_messages(
    session_factory: async_sessionmaker[AsyncSession], task_id: uuid.UUID
) -> list[Message]:
    async with session_factory() as session:
        return list(
            (
                await session.execute(
                    select(Message)
                    .where(Message.task_id == task_id, Message.role == "assistant")
                    .order_by(Message.created_at.asc(), Message.id.asc())
                )
            )
            .scalars()
            .all()
        )


async def _count_events(
    session_factory: async_sessionmaker[AsyncSession], run_id: uuid.UUID, event_type: str
) -> int:
    async with session_factory() as session:
        return int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(TaskEvent)
                    .where(TaskEvent.run_id == run_id, TaskEvent.event_type == event_type)
                )
            ).scalar_one()
        )


async def _persist_message(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    message_id: uuid.UUID,
    conversation_id: uuid.UUID,
    user_id: uuid.UUID,
    task_id: uuid.UUID,
    content: str,
    role: str = "assistant",
    content_type: str = "markdown",
) -> None:
    async with session_factory() as session:
        session.add(
            Message(
                id=message_id,
                conversation_id=conversation_id,
                user_id=user_id,
                task_id=task_id,
                role=role,
                content=content,
                content_type=content_type,
            )
        )
        await session.commit()


async def _verified_run(
    *,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    checkpoints: CheckpointManager,
    objective: str,
    conversation: bool,
):
    from app.providers.fake import FakeProvider

    fixture = await _create_run(session_factory, objective=objective)
    if conversation:
        await _attach_conversation(
            session_factory, user_id=fixture.user_id, task_id=fixture.task_id
        )
    provider = FakeProvider([_response(_plan_payload([_step_payload("calc")]))])
    handler = _handler(
        graph_settings=settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoints,
        provider=provider,
    )
    outcome = await handler.run(fixture.context())
    assert outcome.status == "stage_completed" and outcome.stage_outcome == "verified"
    return fixture, outcome, provider


async def test_success_creates_one_final_message_in_terminal_transaction(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture, outcome, provider = await _verified_run(
        settings=graph_settings,
        session_factory=session_factory,
        checkpoints=checkpoint_manager,
        objective="final message",
        conversation=True,
    )
    service = FinalizationService(session_factory)
    result = await service.finalize_outcome(fixture.context(), outcome)
    assert result.status == "committed"

    messages = await _assistant_messages(session_factory, fixture.task_id)
    assert len(messages) == 1
    message = messages[0]
    assert message.id == final_message_id(fixture.task_id)
    assert message.role == "assistant" and message.content_type == "markdown"
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        conversation = await session.get(Conversation, message.conversation_id)
    assert task is not None and task.final_answer is not None
    assert message.content == task.final_answer
    assert message.task_id == task.id
    assert message.metadata_ is not None
    assert message.metadata_["source"] == "agent_final"
    assert message.metadata_["run_id"] == str(fixture.run_id)
    assert conversation is not None and conversation.message_count == 1
    assert await _count_events(session_factory, fixture.run_id, "assistant_message_created") == 1
    assert await _count_events(session_factory, fixture.run_id, "run_completed") == 1

    repeated = await service.finalize_outcome(fixture.context(), outcome)
    assert repeated.status == "already_terminal"
    assert len(await _assistant_messages(session_factory, fixture.task_id)) == 1
    assert await _count_events(session_factory, fixture.run_id, "assistant_message_created") == 1
    assert len(provider.requests) == 1


async def test_message_content_uses_persisted_final_answer_and_not_conversationless_tasks(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture, outcome, _provider = await _verified_run(
        settings=graph_settings,
        session_factory=session_factory,
        checkpoints=checkpoint_manager,
        objective="no conversation",
        conversation=False,
    )
    result = await FinalizationService(session_factory).finalize_outcome(fixture.context(), outcome)
    assert result.status == "committed"
    assert await _assistant_messages(session_factory, fixture.task_id) == []
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
    assert task is not None and task.status == "completed" and task.final_answer


async def test_failure_does_not_create_assistant_message(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture, _outcome, _provider = await _verified_run(
        settings=graph_settings,
        session_factory=session_factory,
        checkpoints=checkpoint_manager,
        objective="failure message",
        conversation=True,
    )
    result = await FinalizationService(session_factory).finalize_failure(
        fixture.context(),
        stage_outcome="verification_failed",
        failure_reason="controlled failure",
    )
    assert result.status == "committed"
    assert await _assistant_messages(session_factory, fixture.task_id) == []


async def test_concurrent_finalization_creates_exactly_one_message(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture, outcome, _provider = await _verified_run(
        settings=graph_settings,
        session_factory=session_factory,
        checkpoints=checkpoint_manager,
        objective="concurrent final message",
        conversation=True,
    )
    service = FinalizationService(session_factory)
    results = await asyncio.gather(
        service.finalize_outcome(fixture.context(), outcome),
        service.finalize_outcome(fixture.context(), outcome),
    )
    statuses = sorted(result.status for result in results)
    assert "committed" in statuses
    assert statuses.count("committed") == 1
    messages = await _assistant_messages(session_factory, fixture.task_id)
    assert len(messages) == 1
    assert messages[0].id == final_message_id(fixture.task_id)
    assert await _count_events(session_factory, fixture.run_id, "run_completed") == 1
    assert await _count_events(session_factory, fixture.run_id, "assistant_message_created") == 1


async def test_commit_failure_before_commit_leaves_no_message_then_retry_creates_one(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
    fault_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture, outcome, _provider = await _verified_run(
        settings=graph_settings,
        session_factory=session_factory,
        checkpoints=checkpoint_manager,
        objective="before commit message",
        conversation=True,
    )
    _FaultSession.fault = "before"
    service = FinalizationService(fault_factory)
    assert (await service.finalize_outcome(fixture.context(), outcome)).status == "retryable"
    assert await _assistant_messages(session_factory, fixture.task_id) == []
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
    assert task is not None and task.status == "running"

    _FaultSession.fault = "none"
    assert (await service.finalize_outcome(fixture.context(), outcome)).status == "committed"
    messages = await _assistant_messages(session_factory, fixture.task_id)
    assert len(messages) == 1
    assert messages[0].id == final_message_id(fixture.task_id)


async def test_commit_succeeded_but_caller_saw_error_never_duplicates_message(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
    fault_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture, outcome, _provider = await _verified_run(
        settings=graph_settings,
        session_factory=session_factory,
        checkpoints=checkpoint_manager,
        objective="after commit message",
        conversation=True,
    )
    _FaultSession.fault = "after"
    service = FinalizationService(fault_factory)
    assert (await service.finalize_outcome(fixture.context(), outcome)).status == "retryable"
    messages = await _assistant_messages(session_factory, fixture.task_id)
    assert len(messages) == 1
    original_message_id = messages[0].id
    assert await _count_events(session_factory, fixture.run_id, "assistant_message_created") == 1

    # COMMIT 已成功但结果不明确，随后数据库暂时不可达：不得猜测或写 FAILED。
    unavailable = FinalizationService(_UnavailableFactory())  # type: ignore[arg-type]
    unavailable_result = await unavailable.finalize_outcome(fixture.context(), outcome)
    assert unavailable_result.status == "retryable"
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        run = await session.get(ExecutionRun, fixture.run_id)
    assert task is not None and task.status == "completed"
    assert run is not None and run.status == "completed"
    assert len(await _assistant_messages(session_factory, fixture.task_id)) == 1

    _FaultSession.fault = "none"
    repeated = await service.finalize_outcome(
        fixture.context(), replace(outcome, final_answer="different answer")
    )
    assert repeated.status == "already_terminal"
    messages = await _assistant_messages(session_factory, fixture.task_id)
    assert len(messages) == 1 and messages[0].id == original_message_id
    assert await _count_events(session_factory, fixture.run_id, "assistant_message_created") == 1
    assert await _count_events(session_factory, fixture.run_id, "run_completed") == 1


async def test_existing_historical_assistant_message_is_not_duplicated(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture, outcome, _provider = await _verified_run(
        settings=graph_settings,
        session_factory=session_factory,
        checkpoints=checkpoint_manager,
        objective="historical message",
        conversation=True,
    )
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        assert task is not None and task.conversation_id is not None
        historical = Message(
            conversation_id=task.conversation_id,
            user_id=task.user_id,
            task_id=task.id,
            role="assistant",
            content="historical answer",
            content_type="markdown",
        )
        session.add(historical)
        await session.commit()

    result = await FinalizationService(session_factory).finalize_outcome(fixture.context(), outcome)
    assert result.status == "blocked"
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
    assert task is not None and task.status == "failed"
    assert task.failure_reason is not None
    assert task.failure_reason.startswith("finalization_blocked:")
    messages = await _assistant_messages(session_factory, fixture.task_id)
    assert len(messages) == 1 and messages[0].content == "historical answer"


async def test_deterministic_message_id_occupied_by_wrong_role_blocks(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture, outcome, _provider = await _verified_run(
        settings=graph_settings,
        session_factory=session_factory,
        checkpoints=checkpoint_manager,
        objective="wrong role",
        conversation=True,
    )
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        assert task is not None and task.conversation_id is not None
        conversation_id, user_id = task.conversation_id, task.user_id
    occupied_id = final_message_id(fixture.task_id)
    await _persist_message(
        session_factory,
        message_id=occupied_id,
        conversation_id=conversation_id,
        user_id=user_id,
        task_id=fixture.task_id,
        role="user",
        content="occupied by a user message",
    )

    result = await FinalizationService(session_factory).finalize_outcome(fixture.context(), outcome)

    assert result.status == "blocked"
    assert await _assistant_messages(session_factory, fixture.task_id) == []
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        occupied = await session.get(Message, occupied_id)
    assert task is not None and task.status == "failed"
    assert task.failure_reason is not None
    assert task.failure_reason.startswith("finalization_blocked:")
    assert occupied is not None and occupied.role == "user"
    assert await _count_events(session_factory, fixture.run_id, "assistant_message_created") == 0


async def test_deterministic_message_id_with_different_content_blocks(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture, outcome, _provider = await _verified_run(
        settings=graph_settings,
        session_factory=session_factory,
        checkpoints=checkpoint_manager,
        objective="wrong content",
        conversation=True,
    )
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        assert task is not None and task.conversation_id is not None
        conversation_id, user_id = task.conversation_id, task.user_id
    await _persist_message(
        session_factory,
        message_id=final_message_id(fixture.task_id),
        conversation_id=conversation_id,
        user_id=user_id,
        task_id=fixture.task_id,
        content="different answer",
    )

    result = await FinalizationService(session_factory).finalize_outcome(fixture.context(), outcome)

    assert result.status == "blocked"
    messages = await _assistant_messages(session_factory, fixture.task_id)
    assert len(messages) == 1 and messages[0].content == "different answer"
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
    assert task is not None and task.status == "failed"
    assert await _count_events(session_factory, fixture.run_id, "assistant_message_created") == 0


async def test_deterministic_message_id_in_wrong_conversation_blocks(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture, outcome, _provider = await _verified_run(
        settings=graph_settings,
        session_factory=session_factory,
        checkpoints=checkpoint_manager,
        objective="wrong conversation",
        conversation=True,
    )
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        assert task is not None and task.conversation_id is not None
        user_id, expected = task.user_id, outcome.final_answer.strip()
        other = Conversation(user_id=user_id, title="其他会话")
        session.add(other)
        await session.flush()
        other_id = other.id
        await session.commit()
    await _persist_message(
        session_factory,
        message_id=final_message_id(fixture.task_id),
        conversation_id=other_id,
        user_id=user_id,
        task_id=fixture.task_id,
        content=expected,
    )

    result = await FinalizationService(session_factory).finalize_outcome(fixture.context(), outcome)

    assert result.status == "blocked"
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        stored = await session.get(Message, final_message_id(fixture.task_id))
    assert task is not None and task.status == "failed"
    assert stored is not None and stored.conversation_id == other_id
    assert await _count_events(session_factory, fixture.run_id, "assistant_message_created") == 0


async def test_deterministic_message_id_belonging_to_another_task_blocks(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture, outcome, _provider = await _verified_run(
        settings=graph_settings,
        session_factory=session_factory,
        checkpoints=checkpoint_manager,
        objective="wrong task",
        conversation=True,
    )
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        assert task is not None and task.conversation_id is not None
        user_id, expected = task.user_id, outcome.final_answer.strip()
        other_conversation = Conversation(user_id=user_id, title="另一个任务会话")
        session.add(other_conversation)
        await session.flush()
        other_task = Task(
            user_id=user_id,
            conversation_id=other_conversation.id,
            objective="另一个任务",
            status="pending",
        )
        session.add(other_task)
        await session.flush()
        other_task_id, other_conversation_id = other_task.id, other_conversation.id
        await session.commit()
    await _persist_message(
        session_factory,
        message_id=final_message_id(fixture.task_id),
        conversation_id=other_conversation_id,
        user_id=user_id,
        task_id=other_task_id,
        content=expected,
    )

    result = await FinalizationService(session_factory).finalize_outcome(fixture.context(), outcome)

    assert result.status == "blocked"
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        other_task_row = await session.get(Task, other_task_id)
    assert task is not None and task.status == "failed"
    assert other_task_row is not None and other_task_row.status == "pending"
    assert await _count_events(session_factory, fixture.run_id, "assistant_message_created") == 0


async def test_multiple_historical_assistant_messages_block(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture, outcome, _provider = await _verified_run(
        settings=graph_settings,
        session_factory=session_factory,
        checkpoints=checkpoint_manager,
        objective="duplicate assistant rows",
        conversation=True,
    )
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        assert task is not None and task.conversation_id is not None
        conversation_id, user_id, expected = (
            task.conversation_id,
            task.user_id,
            outcome.final_answer.strip(),
        )
    for content in (expected, "another answer"):
        await _persist_message(
            session_factory,
            message_id=uuid.uuid4(),
            conversation_id=conversation_id,
            user_id=user_id,
            task_id=fixture.task_id,
            content=content,
        )

    result = await FinalizationService(session_factory).finalize_outcome(fixture.context(), outcome)

    assert result.status == "blocked"
    assert len(await _assistant_messages(session_factory, fixture.task_id)) == 2
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
    assert task is not None and task.status == "failed"
    assert await _count_events(session_factory, fixture.run_id, "assistant_message_created") == 0


async def test_consistent_historical_message_is_reused_without_new_event(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture, outcome, _provider = await _verified_run(
        settings=graph_settings,
        session_factory=session_factory,
        checkpoints=checkpoint_manager,
        objective="reuse historical message",
        conversation=True,
    )
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        assert task is not None and task.conversation_id is not None
        conversation_id, user_id, expected = (
            task.conversation_id,
            task.user_id,
            outcome.final_answer.strip(),
        )
    historical_id = uuid.uuid4()
    await _persist_message(
        session_factory,
        message_id=historical_id,
        conversation_id=conversation_id,
        user_id=user_id,
        task_id=fixture.task_id,
        content=expected,
    )

    result = await FinalizationService(session_factory).finalize_outcome(fixture.context(), outcome)

    assert result.status == "committed"
    messages = await _assistant_messages(session_factory, fixture.task_id)
    assert len(messages) == 1 and messages[0].id == historical_id
    assert await _count_events(session_factory, fixture.run_id, "assistant_message_created") == 0
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
    assert task is not None and task.status == "completed"


async def test_already_terminal_old_task_without_message_is_not_backfilled(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture, outcome, _provider = await _verified_run(
        settings=graph_settings,
        session_factory=session_factory,
        checkpoints=checkpoint_manager,
        objective="legacy completed without message",
        conversation=True,
    )
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        run = await session.get(ExecutionRun, fixture.run_id)
        assert task is not None and run is not None
        task.status = "completed"
        task.final_answer = "legacy answer"
        run.status = "completed"
        await session.commit()

    result = await FinalizationService(session_factory).finalize_outcome(fixture.context(), outcome)

    assert result.status == "already_terminal"
    assert await _assistant_messages(session_factory, fixture.task_id) == []
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
    assert task is not None and task.final_answer == "legacy answer"
    assert await _count_events(session_factory, fixture.run_id, "run_completed") == 0


async def test_deleted_conversation_with_existing_message_is_not_reused(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture, outcome, _provider = await _verified_run(
        settings=graph_settings,
        session_factory=session_factory,
        checkpoints=checkpoint_manager,
        objective="deleted conversation with message",
        conversation=True,
    )
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        assert task is not None and task.conversation_id is not None
        conversation_id, user_id, expected = (
            task.conversation_id,
            task.user_id,
            outcome.final_answer.strip(),
        )
    historical_id = uuid.uuid4()
    await _persist_message(
        session_factory,
        message_id=historical_id,
        conversation_id=conversation_id,
        user_id=user_id,
        task_id=fixture.task_id,
        content=expected,
    )
    async with session_factory() as session:
        conversation = await session.get(Conversation, conversation_id)
        assert conversation is not None
        conversation.deleted_at = datetime.now(UTC)
        await session.commit()

    result = await FinalizationService(session_factory).finalize_outcome(fixture.context(), outcome)

    assert result.status == "committed"
    messages = await _assistant_messages(session_factory, fixture.task_id)
    assert len(messages) == 1 and messages[0].id == historical_id
    assert await _count_events(session_factory, fixture.run_id, "assistant_message_created") == 0
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
    assert task is not None and task.status == "completed"


async def _takeover_context(fixture, session_factory) -> ExecutionContext:
    async with session_factory() as session:
        await session.execute(
            update(ExecutionRun)
            .where(ExecutionRun.id == fixture.run_id)
            .values(lease_expires_at=func.clock_timestamp() - text("interval '5 seconds'"))
        )
        await session.commit()
    async with session_factory() as session:
        fence = await ExecutionRunRepository(session).acquire_lease(
            fixture.run_id, owner="message-recovery", ttl_seconds=60
        )
        assert fence is not None
        await session.commit()
    return ExecutionContext(
        run_id=fixture.run_id,
        task_id=fixture.task_id,
        user_id=fixture.user_id,
        instance_id=fence.owner,
        fence=fence,
        shutdown_event=fixture.shutdown_event,
    )


async def test_recovery_supplement_creates_final_message_without_rerun(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture, _outcome, provider = await _verified_run(
        settings=graph_settings,
        session_factory=session_factory,
        checkpoints=checkpoint_manager,
        objective="recovery final message",
        conversation=True,
    )
    assert len(provider.requests) == 1
    context = await _takeover_context(fixture, session_factory)
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    )
    resumed = await handler.run(context)
    assert resumed.status == "stage_completed" and resumed.stage_outcome == "verified"
    assert len(provider.requests) == 1
    result = await FinalizationService(session_factory).finalize_outcome(context, resumed)
    assert result.status == "committed"
    messages = await _assistant_messages(session_factory, fixture.task_id)
    assert len(messages) == 1
    assert messages[0].id == final_message_id(fixture.task_id)
    assert await _count_events(session_factory, fixture.run_id, "run_completed") == 1


async def test_old_generation_cannot_create_final_message(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture, outcome, provider = await _verified_run(
        settings=graph_settings,
        session_factory=session_factory,
        checkpoints=checkpoint_manager,
        objective="stale final message",
        conversation=True,
    )
    stale_context = fixture.context()
    new_context = await _takeover_context(fixture, session_factory)
    service = FinalizationService(session_factory)

    stale = await service.finalize_outcome(stale_context, outcome)
    assert stale.status == "rejected"
    assert await _assistant_messages(session_factory, fixture.task_id) == []

    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    )
    resumed = await handler.run(new_context)
    assert resumed.stage_outcome == "verified"
    committed = await service.finalize_outcome(new_context, resumed)
    assert committed.status == "committed"
    assert len(await _assistant_messages(session_factory, fixture.task_id)) == 1


async def test_cancel_and_terminal_race_keeps_message_consistent(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture, outcome, _provider = await _verified_run(
        settings=graph_settings,
        session_factory=session_factory,
        checkpoints=checkpoint_manager,
        objective="cancel message race",
        conversation=True,
    )
    service = FinalizationService(session_factory)

    async def cancel() -> str:
        async with session_factory() as session:
            try:
                await TaskService(session, fixture.user_id).cancel(fixture.task_id)
                await session.commit()
                return "cancelled"
            except InvalidStateError:
                await session.rollback()
                return "not_cancellable"

    results = await asyncio.gather(
        service.finalize_outcome(fixture.context(), outcome),
        cancel(),
        return_exceptions=True,
    )
    assert not any(isinstance(result, BaseException) for result in results)
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        run = await session.get(ExecutionRun, fixture.run_id)
    assert task is not None and run is not None
    assert task.status == run.status and task.status in ("completed", "cancelled")
    messages = await _assistant_messages(session_factory, fixture.task_id)
    if task.status == "completed":
        assert len(messages) == 1 and messages[0].content == task.final_answer
        assert await _count_events(session_factory, fixture.run_id, "run_completed") == 1
    else:
        assert messages == []
        assert await _count_events(session_factory, fixture.run_id, "run_cancelled") == 1


async def _create_task_in_conversation(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    objective: str,
) -> RunFixture:
    async with session_factory() as session:
        task = Task(
            user_id=user_id,
            conversation_id=conversation_id,
            objective=objective,
            status="pending",
        )
        session.add(task)
        await session.flush()
        run = ExecutionRun(
            task_id=task.id,
            run_number=1,
            thread_id=f"tf-{task.id}-{uuid.uuid4()}",
            status="pending",
        )
        session.add(run)
        await session.flush()
        await session.commit()
        task_id, run_id, thread_id = task.id, run.id, run.thread_id

    async with session_factory() as session:
        fence = await ExecutionRunRepository(session).acquire_lease(
            run_id, owner=f"graph-{uuid.uuid4().hex[:8]}", ttl_seconds=60
        )
        assert fence is not None
        await session.commit()
    started = await RunStateService(session_factory).start_run(
        ClaimedRun(run_id=run_id, task_id=task_id, user_id=user_id, fence=fence)
    )
    assert started
    return RunFixture(
        user_id=user_id,
        task_id=task_id,
        run_id=run_id,
        thread_id=thread_id,
        fence=fence,
    )


async def test_two_tasks_in_one_conversation_keep_message_order(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from app.providers.fake import FakeProvider

    async with session_factory() as session:
        user = await UserRepository(session).create(
            email=f"order-{uuid.uuid4().hex}@example.com", password_hash="h", nickname=None
        )
        conversation = Conversation(user_id=user.id, title="并发顺序")
        session.add(conversation)
        await session.commit()
        user_id, conversation_id = user.id, conversation.id

    first = await _create_task_in_conversation(
        session_factory,
        user_id=user_id,
        conversation_id=conversation_id,
        objective="并发任务一",
    )
    second = await _create_task_in_conversation(
        session_factory,
        user_id=user_id,
        conversation_id=conversation_id,
        objective="并发任务二",
    )
    provider = FakeProvider(
        [
            _response(_plan_payload([_step_payload("calc")])),
            _response(_plan_payload([_step_payload("calc")])),
        ]
    )
    handler = _handler(
        graph_settings=graph_settings,
        session_factory=session_factory,
        checkpoint_manager=checkpoint_manager,
        provider=provider,
    )
    first_outcome = await handler.run(first.context())
    second_outcome = await handler.run(second.context())
    assert first_outcome.stage_outcome == "verified"
    assert second_outcome.stage_outcome == "verified"

    service = FinalizationService(session_factory)
    results = await asyncio.gather(
        service.finalize_outcome(first.context(), first_outcome),
        service.finalize_outcome(second.context(), second_outcome),
    )
    assert all(result.status == "committed" for result in results)

    async with session_factory() as session:
        messages = list(
            (
                await session.execute(
                    select(Message)
                    .where(
                        Message.conversation_id == conversation_id,
                        Message.role == "assistant",
                    )
                    .order_by(Message.created_at.asc(), Message.id.asc())
                )
            )
            .scalars()
            .all()
        )
        conversation = await session.get(Conversation, conversation_id)
        first_task = await session.get(Task, first.task_id)
        second_task = await session.get(Task, second.task_id)
    assert len(messages) == 2
    assert conversation is not None and conversation.message_count == 2
    timestamps = [message.created_at for message in messages]
    assert timestamps == sorted(timestamps)
    assert {message.task_id for message in messages} == {first.task_id, second.task_id}
    assert first_task is not None and second_task is not None
    assert {message.content for message in messages} == {
        first_task.final_answer,
        second_task.final_answer,
    }


async def test_deleted_conversation_does_not_block_terminal_commit(
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture, outcome, _provider = await _verified_run(
        settings=graph_settings,
        session_factory=session_factory,
        checkpoints=checkpoint_manager,
        objective="deleted conversation",
        conversation=True,
    )
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        assert task is not None and task.conversation_id is not None
        conversation = await session.get(Conversation, task.conversation_id)
        assert conversation is not None
        conversation.deleted_at = datetime.now(UTC)
        await session.commit()

    result = await FinalizationService(session_factory).finalize_outcome(fixture.context(), outcome)
    assert result.status == "committed"
    assert await _assistant_messages(session_factory, fixture.task_id) == []
