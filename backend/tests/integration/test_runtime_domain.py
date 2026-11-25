"""Runtime domain tests: atomic Task+Run+Message, idempotency and DB invariants."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.exceptions import IdempotencyConflictError, InvalidStateError, NotFoundError
from app.core.idempotency import build_request_fingerprint
from app.models.approval import Approval
from app.models.execution_run import ExecutionRun
from app.models.execution_step import ExecutionStep
from app.models.message import Message
from app.models.task import Task
from app.models.task_event import TaskEvent
from app.models.tool_call import ToolCall
from app.models.tool_result import ToolResult
from app.models.user import User
from app.repositories.execution_run import ExecutionRunRepository
from app.repositories.user import UserRepository
from app.schemas.task import TaskCreate
from app.services.conversation import ConversationService
from app.services.message import MessageService
from app.services.task import TaskService


async def _create_user(session_factory: async_sessionmaker[AsyncSession]) -> uuid.UUID:
    async with session_factory() as session:
        user = await UserRepository(session).create(
            email=f"{uuid.uuid4()}@example.com", password_hash="h", nickname=None
        )
        await session.commit()
        return user.id


async def _counts(
    session_factory: async_sessionmaker[AsyncSession], task_id: uuid.UUID | None = None
) -> tuple[int, int, int]:
    async with session_factory() as session:
        task_stmt = select(func.count()).select_from(Task)
        run_stmt = select(func.count()).select_from(ExecutionRun)
        msg_stmt = select(func.count()).select_from(Message)
        if task_id is not None:
            task_stmt = task_stmt.where(Task.id == task_id)
            run_stmt = run_stmt.where(ExecutionRun.task_id == task_id)
            msg_stmt = msg_stmt.where(Message.task_id == task_id)
        tasks = int((await session.execute(task_stmt)).scalar_one())
        runs = int((await session.execute(run_stmt)).scalar_one())
        messages = int((await session.execute(msg_stmt)).scalar_one())
    return tasks, runs, messages


async def test_task_run_message_created_in_one_transaction(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        conversation = await ConversationService(session, user_id).create("ctx")
        await session.commit()
        conversation_id = conversation.id

    async with session_factory() as session:
        task, created = await TaskService(session, user_id).create(
            TaskCreate(objective="atomic", conversation_id=conversation_id), None
        )
        assert created is True
        await session.commit()
        task_id = task.id

    async with session_factory() as session:
        runs = (
            (await session.execute(select(ExecutionRun).where(ExecutionRun.task_id == task_id)))
            .scalars()
            .all()
        )
        messages = (
            (await session.execute(select(Message).where(Message.task_id == task_id)))
            .scalars()
            .all()
        )
        stored = await session.get(Task, task_id)
    assert len(runs) == 1 and runs[0].status == "pending" and runs[0].run_number == 1
    assert len(messages) == 1
    assert messages[0].role == "user" and messages[0].content == "atomic"
    assert stored is not None
    assert stored.total_cost is None and stored.cost_status == "unknown"


async def test_run_failure_rolls_back_task_and_message(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        conversation = await ConversationService(session, user_id).create("rollback")
        await session.commit()
        conversation_id = conversation.id

    async def fail_create(*args: object, **kwargs: object) -> ExecutionRun:
        raise RuntimeError("forced run failure")

    monkeypatch.setattr(ExecutionRunRepository, "create_initial", fail_create)
    async with session_factory() as session:
        with pytest.raises(RuntimeError, match="forced run failure"):
            await TaskService(session, user_id).create(
                TaskCreate(objective="rollback", conversation_id=conversation_id), None
            )
        await session.rollback()
    assert await _counts(session_factory) == (0, 0, 0)


async def test_message_failure_rolls_back_task_and_run(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        conversation = await ConversationService(session, user_id).create("rollback")
        await session.commit()
        conversation_id = conversation.id

    async def fail_message(*args: object, **kwargs: object) -> Message:
        raise RuntimeError("forced message failure")

    monkeypatch.setattr(MessageService, "create_message", fail_message)
    async with session_factory() as session:
        with pytest.raises(RuntimeError, match="forced message failure"):
            await TaskService(session, user_id).create(
                TaskCreate(objective="rollback", conversation_id=conversation_id), None
            )
        await session.rollback()
    assert await _counts(session_factory) == (0, 0, 0)


async def test_idempotency_same_key_different_request_conflicts(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        first, created = await TaskService(session, user_id).create(
            TaskCreate(objective="original"), "key-conflict"
        )
        await session.commit()
        assert created is True
        first_id = first.id

    async with session_factory() as session:
        with pytest.raises(IdempotencyConflictError) as exc_info:
            await TaskService(session, user_id).create(
                TaskCreate(objective="different"), "key-conflict"
            )
        await session.rollback()
    assert exc_info.value.code == 40904
    assert await _counts(session_factory) == (1, 1, 0)
    assert first_id


async def test_idempotency_with_conversation_creates_one_message(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        conversation = await ConversationService(session, user_id).create("idem")
        await session.commit()
        conversation_id = conversation.id

    async def create() -> uuid.UUID:
        async with session_factory() as session:
            task, _ = await TaskService(session, user_id).create(
                TaskCreate(objective="same", conversation_id=conversation_id), "key-msg"
            )
            await session.commit()
            return task.id

    ids = await asyncio.gather(create(), create(), create())
    assert len(set(ids)) == 1
    assert await _counts(session_factory, ids[0]) == (1, 1, 1)


async def test_fingerprint_ignores_config_key_order(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        first, _ = await TaskService(session, user_id).create(
            TaskCreate(objective="same", config={"a": 1, "b": 2}), "key-order"
        )
        await session.commit()
        first_id = first.id
    async with session_factory() as session:
        second, created = await TaskService(session, user_id).create(
            TaskCreate(objective="same", config={"b": 2, "a": 1}), "key-order"
        )
        await session.commit()
    assert created is False and second.id == first_id


async def test_historical_task_without_run_is_not_backfilled(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory)
    fingerprint = build_request_fingerprint(objective="legacy", conversation_id=None, config={})
    async with session_factory() as session:
        task = Task(
            user_id=user_id,
            objective="legacy",
            status="pending",
            total_cost=None,
            cost_status="unknown",
            idempotency_key="legacy-key",
            idempotency_fingerprint=fingerprint,
        )
        session.add(task)
        await session.commit()
        task_id = task.id

    async with session_factory() as session:
        replayed, created = await TaskService(session, user_id).create(
            TaskCreate(objective="legacy"), "legacy-key"
        )
        await session.commit()
        assert created is False and replayed.id == task_id
        cancelled = await TaskService(session, user_id).cancel(task_id)
        await session.commit()
        assert cancelled.status == "cancelled"

    async with session_factory() as session:
        runs = (await session.execute(select(func.count()).select_from(ExecutionRun))).scalar_one()
        events = (await session.execute(select(func.count()).select_from(TaskEvent))).scalar_one()
    assert runs == 0 and events == 0


async def test_cancel_marks_run_and_appends_run_event(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        task, _ = await TaskService(session, user_id).create(TaskCreate(objective="cancel"), None)
        await session.commit()
        task_id = task.id
    async with session_factory() as session:
        await TaskService(session, user_id).cancel(task_id)
        await session.commit()

    async with session_factory() as session:
        run = (
            await session.execute(select(ExecutionRun).where(ExecutionRun.task_id == task_id))
        ).scalar_one()
        event = (
            await session.execute(select(TaskEvent).where(TaskEvent.task_id == task_id))
        ).scalar_one()
        assert run.status == "cancelled" and run.completed_at is not None
        assert event.event_type == "run_cancelled"
        assert event.run_id == run.id and event.sequence_number == 1
        assert event.event_data == {"reason": "user_cancelled"}
        fence = await ExecutionRunRepository(session).acquire_lease(
            run.id, owner="worker", ttl_seconds=60
        )
        assert fence is None
        with pytest.raises(InvalidStateError):
            from app.repositories.task_event import TaskEventRepository

            await TaskEventRepository(session).append_run_event(
                run_id=run.id, event_type="late", event_source="runtime"
            )


async def test_one_active_run_per_task_and_monotonic_run_numbers(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        task, _ = await TaskService(session, user_id).create(TaskCreate(objective="runs"), None)
        await session.commit()
        task_id = task.id
    async with session_factory() as session:
        session.add(
            ExecutionRun(
                task_id=task_id, run_number=2, thread_id=f"tf-{uuid.uuid4()}", status="pending"
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()

    async with session_factory() as session:
        await session.execute(
            update(ExecutionRun)
            .where(ExecutionRun.task_id == task_id)
            .values(status="completed", completed_at=datetime.now(UTC))
        )
        session.add(
            ExecutionRun(
                task_id=task_id, run_number=2, thread_id=f"tf-{uuid.uuid4()}", status="pending"
            )
        )
        await session.commit()
        pending_run = (
            await session.execute(
                select(ExecutionRun).where(
                    ExecutionRun.task_id == task_id, ExecutionRun.status == "pending"
                )
            )
        ).scalar_one()
        assert pending_run.run_number == 2


async def test_duplicate_thread_id_rejected_across_tasks(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory)
    thread_id = f"tf-dup-{uuid.uuid4()}"
    async with session_factory() as session:
        one = Task(user_id=user_id, objective="one", status="pending")
        two = Task(user_id=user_id, objective="two", status="pending")
        session.add_all([one, two])
        await session.flush()
        session.add_all(
            [
                ExecutionRun(task_id=one.id, run_number=1, thread_id=thread_id, status="pending"),
                ExecutionRun(task_id=two.id, run_number=1, thread_id=thread_id, status="pending"),
            ]
        )
        with pytest.raises(IntegrityError):
            await session.flush()


async def test_duplicate_run_number_rejected(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        task = Task(user_id=user_id, objective="dup", status="pending")
        session.add(task)
        await session.flush()
        session.add(
            ExecutionRun(
                task_id=task.id, run_number=1, thread_id=f"a-{uuid.uuid4()}", status="pending"
            )
        )
        await session.flush()
        session.add(
            ExecutionRun(
                task_id=task.id, run_number=1, thread_id=f"b-{uuid.uuid4()}", status="failed"
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()


async def test_concurrent_active_run_creation_has_one_winner(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        task = Task(user_id=user_id, objective="race", status="pending")
        session.add(task)
        await session.commit()
        task_id = task.id

    async def insert() -> str:
        async with session_factory() as session:
            session.add(
                ExecutionRun(
                    task_id=task_id,
                    run_number=2,
                    thread_id=f"tf-race-{uuid.uuid4()}",
                    status="pending",
                )
            )
            try:
                await session.commit()
                return "created"
            except IntegrityError:
                await session.rollback()
                return "rejected"

    outcomes = await asyncio.gather(insert(), insert())
    assert sorted(outcomes) == ["created", "rejected"]


async def test_cost_semantics_unknown_is_null_and_zero_is_actual(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        task, _ = await TaskService(session, user_id).create(TaskCreate(objective="cost"), None)
        await session.commit()
        task_id = task.id
        assert task.total_cost is None and task.cost_status == "unknown"

    async with session_factory() as session:
        await session.execute(
            update(Task)
            .where(Task.id == task_id)
            .values(total_cost=Decimal("0.000000"), cost_status="actual")
        )
        await session.commit()
        stored = await session.get(Task, task_id)
        assert stored is not None
        assert stored.total_cost == Decimal("0") and stored.cost_status == "actual"

    async with session_factory() as session:
        with pytest.raises(IntegrityError):
            await session.execute(
                update(Task)
                .where(Task.id == task_id)
                .values(total_cost=Decimal("0"), cost_status="unknown")
            )
            await session.flush()
        await session.rollback()
    async with session_factory() as session:
        with pytest.raises(IntegrityError):
            await session.execute(
                update(Task)
                .where(Task.id == task_id)
                .values(cost_status="estimated", total_cost=None)
            )
            await session.flush()


@pytest.mark.parametrize("cost_status", ["bogus", "", "unknown-ish"])
async def test_invalid_cost_status_rejected(
    session_factory: async_sessionmaker[AsyncSession], cost_status: str
) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        task = Task(user_id=user_id, objective="bad-cost", status="pending")
        session.add(task)
        await session.flush()
        with pytest.raises(IntegrityError):
            await session.execute(
                update(Task).where(Task.id == task.id).values(cost_status=cost_status)
            )
            await session.flush()


async def test_negative_cost_rejected(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        task = Task(user_id=user_id, objective="bad-cost", status="pending")
        session.add(task)
        await session.flush()
        with pytest.raises(IntegrityError):
            await session.execute(
                update(Task).where(Task.id == task.id).values(total_cost=Decimal("-1"))
            )
            await session.flush()


async def test_second_user_message_for_task_rejected(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        conversation = await ConversationService(session, user_id).create("msg")
        await session.commit()
        conversation_id = conversation.id
    async with session_factory() as session:
        task, _ = await TaskService(session, user_id).create(
            TaskCreate(objective="one", conversation_id=conversation_id), None
        )
        await session.commit()
        task_id = task.id
    async with session_factory() as session:
        session.add(
            Message(
                conversation_id=conversation_id,
                user_id=user_id,
                task_id=task_id,
                role="user",
                content="duplicate",
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()


async def test_cross_user_message_and_task_links_rejected(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    owner_id = await _create_user(session_factory)
    other_id = await _create_user(session_factory)
    async with session_factory() as session:
        owner_conv = await ConversationService(session, owner_id).create("owner")
        other_conv = await ConversationService(session, other_id).create("other")
        await session.commit()
        owner_task, _ = await TaskService(session, owner_id).create(
            TaskCreate(objective="owner", conversation_id=owner_conv.id), None
        )
        await session.commit()
        owner_task_id = owner_task.id
        other_conv_id = other_conv.id

    async with session_factory() as session:
        session.add(
            Message(
                conversation_id=other_conv_id,
                user_id=other_id,
                task_id=owner_task_id,
                role="user",
                content="cross",
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()


async def _make_run_with_step(
    session: AsyncSession, *, user_id: uuid.UUID, suffix: str
) -> tuple[ExecutionRun, ExecutionStep]:
    task = Task(user_id=user_id, objective=f"tool-{suffix}", status="pending")
    session.add(task)
    await session.flush()
    run = ExecutionRun(
        task_id=task.id,
        run_number=1,
        thread_id=f"tf-tool-{suffix}-{uuid.uuid4()}",
        status="running",
    )
    session.add(run)
    await session.flush()
    step = ExecutionStep(
        run_id=run.id,
        logical_id=f"step-{suffix}",
        plan_version=1,
        step_index=0,
        step_type="tool",
        name="step",
        status="pending",
    )
    session.add(step)
    await session.flush()
    return run, step


async def test_cross_run_step_binding_rejected(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        run_a, step_a = await _make_run_with_step(session, user_id=user_id, suffix="a")
        run_b, _ = await _make_run_with_step(session, user_id=user_id, suffix="b")
        session.add(
            ToolCall(
                run_id=run_b.id,
                step_id=step_a.id,
                logical_call_id="call",
                tool_name="tool",
                request_hash="a" * 64,
                input_params={},
                status="pending",
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()
        assert run_a.id != run_b.id


async def test_model_tool_call_id_is_not_global_but_logical_id_is_run_scoped(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        run_a, step_a = await _make_run_with_step(session, user_id=user_id, suffix="id-a")
        run_b, step_b = await _make_run_with_step(session, user_id=user_id, suffix="id-b")
        session.add_all(
            [
                ToolCall(
                    run_id=run_a.id,
                    step_id=step_a.id,
                    logical_call_id="call-1",
                    model_tool_call_id="provider-call-1",
                    tool_name="tool",
                    request_hash="1" * 64,
                    input_params={"x": 1},
                    status="pending",
                ),
                ToolCall(
                    run_id=run_b.id,
                    step_id=step_b.id,
                    logical_call_id="call-1",
                    model_tool_call_id="provider-call-1",
                    tool_name="tool",
                    request_hash="2" * 64,
                    input_params={"x": 2},
                    status="pending",
                ),
            ]
        )
        await session.commit()

    async with session_factory() as session:
        run, step = await _make_run_with_step(session, user_id=user_id, suffix="id-c")
        session.add(
            ToolCall(
                run_id=run.id,
                step_id=step.id,
                logical_call_id="call-1",
                tool_name="tool",
                request_hash="3" * 64,
                input_params={},
                status="pending",
            )
        )
        await session.flush()
        # Same logical call id in another run is allowed; within this run it is not.
        session.add(
            ToolCall(
                run_id=run.id,
                step_id=step.id,
                logical_call_id="call-1",
                tool_name="tool",
                request_hash="4" * 64,
                input_params={},
                status="pending",
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()


async def test_tool_idempotency_key_is_globally_unique(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        run_a, step_a = await _make_run_with_step(session, user_id=user_id, suffix="key-a")
        run_b, step_b = await _make_run_with_step(session, user_id=user_id, suffix="key-b")
        session.add_all(
            [
                ToolCall(
                    run_id=run_a.id,
                    step_id=step_a.id,
                    logical_call_id="key-1",
                    tool_name="tool",
                    request_hash="5" * 64,
                    idempotency_key="stable-idempotency-key",
                    input_params={},
                    status="pending",
                ),
                ToolCall(
                    run_id=run_b.id,
                    step_id=step_b.id,
                    logical_call_id="key-2",
                    tool_name="tool",
                    request_hash="6" * 64,
                    idempotency_key="stable-idempotency-key",
                    input_params={},
                    status="pending",
                ),
            ]
        )
        with pytest.raises(IntegrityError):
            await session.flush()


async def test_tool_result_attempt_history_and_outcomes(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        run, step = await _make_run_with_step(session, user_id=user_id, suffix="res")
        call = ToolCall(
            run_id=run.id,
            step_id=step.id,
            logical_call_id="call-res",
            tool_name="search",
            request_hash="b" * 64,
            input_params={"q": "x"},
            status="uncertain",
        )
        session.add(call)
        await session.flush()
        session.add_all(
            [
                ToolResult(tool_call_id=call.id, attempt_number=1, outcome="failed"),
                ToolResult(tool_call_id=call.id, attempt_number=2, outcome="uncertain"),
                ToolResult(tool_call_id=call.id, attempt_number=3, outcome="succeeded"),
            ]
        )
        await session.commit()
        attempts = (
            await session.execute(
                select(ToolResult)
                .where(ToolResult.tool_call_id == call.id)
                .order_by(ToolResult.attempt_number)
            )
        ).scalars()
        assert [r.outcome for r in attempts] == ["failed", "uncertain", "succeeded"]
        session.add(ToolResult(tool_call_id=call.id, attempt_number=3, outcome="failed"))
        with pytest.raises(IntegrityError):
            await session.flush()


async def test_invalid_tool_outcome_rejected(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        run, step = await _make_run_with_step(session, user_id=user_id, suffix="bad")
        call = ToolCall(
            run_id=run.id,
            step_id=step.id,
            logical_call_id="bad-call",
            tool_name="search",
            request_hash="c" * 64,
            input_params={},
            status="pending",
        )
        session.add(call)
        await session.flush()
        session.add(ToolResult(tool_call_id=call.id, attempt_number=1, outcome="bogus"))
        with pytest.raises(IntegrityError):
            await session.flush()


async def test_approval_binds_exact_tool_parameters_and_owner(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    owner_id = await _create_user(session_factory)
    other_id = await _create_user(session_factory)
    async with session_factory() as session:
        run, step = await _make_run_with_step(session, user_id=owner_id, suffix="appr")
        task_id = run.task_id
        call = ToolCall(
            run_id=run.id,
            step_id=step.id,
            logical_call_id="approval-call",
            tool_name="transfer",
            request_hash="d" * 64,
            input_params={"amount": 10},
            status="pending",
            requires_approval=True,
        )
        session.add(call)
        await session.flush()
        now = datetime.now(UTC)
        common = {
            "task_id": task_id,
            "run_id": run.id,
            "tool_call_id": call.id,
            "approval_type": "tool",
            "title": "approve",
            "risk_level": "high",
            "expires_at": now + timedelta(hours=1),
        }
        session.add(
            Approval(
                **common,
                user_id=owner_id,
                request_hash="e" * 64,
                status="pending",
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()

    async with session_factory() as session:
        run, step = await _make_run_with_step(session, user_id=owner_id, suffix="appr2")
        call = ToolCall(
            run_id=run.id,
            step_id=step.id,
            logical_call_id="approval-call-2",
            tool_name="transfer",
            request_hash="f" * 64,
            input_params={"amount": 20},
            status="pending",
            requires_approval=True,
        )
        session.add(call)
        await session.flush()
        now = datetime.now(UTC)
        session.add(
            Approval(
                task_id=run.task_id,
                run_id=run.id,
                user_id=other_id,
                tool_call_id=call.id,
                approval_type="tool",
                title="approve",
                risk_level="high",
                request_hash=call.request_hash,
                status="pending",
                expires_at=now + timedelta(hours=1),
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()


async def test_approval_decision_consistency_check(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        task = Task(user_id=user_id, objective="approval", status="pending")
        session.add(task)
        await session.flush()
        run = ExecutionRun(
            task_id=task.id, run_number=1, thread_id=f"tf-appr-{uuid.uuid4()}", status="running"
        )
        session.add(run)
        await session.flush()
        now = datetime.now(UTC)
        session.add(
            Approval(
                task_id=task.id,
                run_id=run.id,
                user_id=user_id,
                approval_type="manual",
                title="manual",
                risk_level="low",
                request_hash="a" * 64,
                status="approved",
                expires_at=now + timedelta(hours=1),
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()


async def test_task_event_run_must_belong_to_task(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        first = Task(user_id=user_id, objective="one", status="pending")
        second = Task(user_id=user_id, objective="two", status="pending")
        session.add_all([first, second])
        await session.flush()
        run = ExecutionRun(
            task_id=first.id, run_number=1, thread_id=f"tf-event-{uuid.uuid4()}", status="running"
        )
        session.add(run)
        await session.flush()
        session.add(
            TaskEvent(
                task_id=second.id,
                run_id=run.id,
                event_type="bad",
                event_source="runtime",
                sequence_number=1,
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()


async def test_invalid_runtime_statuses_rejected(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _create_user(session_factory)
    async with session_factory() as session:
        task = Task(user_id=user_id, objective="bad", status="pending")
        session.add(task)
        await session.flush()
        session.add(
            ExecutionRun(
                task_id=task.id,
                run_number=1,
                thread_id=f"tf-bad-{uuid.uuid4()}",
                status="bogus",
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()


async def test_message_service_is_scoped_to_conversation_owner(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    owner_id = await _create_user(session_factory)
    other_id = await _create_user(session_factory)
    async with session_factory() as session:
        conv = await ConversationService(session, owner_id).create("scope")
        await session.commit()
        task, _ = await TaskService(session, owner_id).create(
            TaskCreate(objective="scope", conversation_id=conv.id), None
        )
        await session.commit()
        task_id = task.id
        conv_id = conv.id
    async with session_factory() as session:
        listed, total = await MessageService(session, owner_id).list_messages(
            conversation_id=conv_id, page=1, page_size=10
        )
        assert total == 1 and listed[0].task_id == task_id
        with pytest.raises(NotFoundError):
            await MessageService(session, other_id).list_messages(
                conversation_id=conv_id, page=1, page_size=10
            )
        assert (await session.get(User, owner_id)) is not None
