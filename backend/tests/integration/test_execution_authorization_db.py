"""Account-state execution authorization gates (Phase 03-C C-C)."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from langgraph.checkpoint.base import empty_checkpoint
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.checkpoint import CheckpointFenceError, CheckpointManager
from app.agent.fencing import lock_run_fenced
from app.agent.recovery import RecoveryService
from app.core.config import Settings
from app.models.execution_run import ExecutionRun
from app.models.task import Task
from app.repositories.execution_run import ClaimedRun, ExecutionRunRepository
from app.repositories.user import UserRepository
from app.services.account_lifecycle import AccountLifecycleService
from app.services.execution_authorization import AccountExecutionBlockedError
from app.services.finalization import FinalizationService
from app.services.run import RunStateService
from app.services.tool_execution import (
    PlannedToolCall,
    ToolExecutionContext,
    ToolExecutionPolicy,
    ToolExecutionService,
)
from app.tools.registry import build_default_registry
from tests.conftest import make_settings
from tests.integration.test_graph_handler_runtime import _run_fixture


@pytest.fixture
def gate_settings(migrated_db: str) -> Settings:
    return make_settings(
        migrated_db,
        checkpoint_pool_min_size=1,
        checkpoint_pool_max_size=4,
        checkpoint_lock_timeout_seconds=2,
        checkpoint_statement_timeout_seconds=10,
    )


@pytest_asyncio.fixture
async def checkpoint_manager(
    gate_settings: Settings,
    checkpoint_ready: str,
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[CheckpointManager]:
    manager = CheckpointManager(gate_settings)
    await manager.start()
    try:
        yield manager
    finally:
        await manager.close()


async def _disable(session_factory: async_sessionmaker[AsyncSession], user_id: uuid.UUID) -> None:
    async with session_factory() as session:
        await AccountLifecycleService(session).disable_user(
            user_id, actor_id="operator", reason="gate test"
        )
        await session.commit()


async def _pending_claimed(
    session_factory: async_sessionmaker[AsyncSession],
) -> ClaimedRun:
    async with session_factory() as session:
        user = await UserRepository(session).create(
            email=f"gate-{uuid.uuid4().hex}@example.com", password_hash="h", nickname=None
        )
        task = Task(user_id=user.id, objective="gate", status="pending")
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
        user_id, task_id, run_id = user.id, task.id, run.id
    async with session_factory() as session:
        fence = await ExecutionRunRepository(session).acquire_lease(
            run_id, owner="gate-worker", ttl_seconds=60
        )
        assert fence is not None
        await session.commit()
    return ClaimedRun(run_id=run_id, task_id=task_id, user_id=user_id, fence=fence)


async def test_begin_execution_and_finish_run_are_blocked_after_disable(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    claimed = await _pending_claimed(session_factory)
    await _disable(session_factory, claimed.user_id)

    assert await RunStateService(session_factory).begin_execution(claimed) is False
    async with session_factory() as session:
        task = await session.get(Task, claimed.task_id)
        run = await session.get(ExecutionRun, claimed.run_id)
    assert task is not None and task.status == "pending"
    assert run is not None and run.status == "pending"

    fixture = await _run_fixture(session_factory, "finish gate")
    await _disable(session_factory, fixture.user_id)
    finished = await RunStateService(session_factory).finish_run(
        ClaimedRun(
            run_id=fixture.run_id,
            task_id=fixture.task_id,
            user_id=fixture.user_id,
            fence=fixture.fence,
        ),
        status="completed",
        final_answer="should not be written",
    )
    assert finished is False
    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        run = await session.get(ExecutionRun, fixture.run_id)
    assert task is not None and task.status == "running" and task.final_answer is None
    assert run is not None and run.status == "running"


async def test_fenced_run_lock_and_tool_prepare_are_blocked_after_disable(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _run_fixture(session_factory, "tool gate")
    await _disable(session_factory, fixture.user_id)

    async with session_factory() as session:
        with pytest.raises(AccountExecutionBlockedError):
            await lock_run_fenced(
                session,
                run_id=fixture.run_id,
                task_id=fixture.task_id,
                user_id=fixture.user_id,
                fence=fixture.fence,
            )
        await session.rollback()

    service = ToolExecutionService(
        session_factory=session_factory,
        registry=build_default_registry(),
        policy=ToolExecutionPolicy(approval_supported=True),
    )
    context = ToolExecutionContext(
        task_id=fixture.task_id,
        run_id=fixture.run_id,
        user_id=fixture.user_id,
        step_logical_id="step-1",
    )
    with pytest.raises(AccountExecutionBlockedError):
        await service.prepare_call(
            PlannedToolCall(
                logical_call_id="call-1",
                tool_name="calculator",
                arguments={"expression": "1+1"},
            ),
            context=context,
            fence=fixture.fence,
        )


async def test_finalization_does_not_write_after_disable(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _run_fixture(session_factory, "finalization gate")
    await _disable(session_factory, fixture.user_id)

    result = await FinalizationService(session_factory).finalize_success(
        fixture.context(), final_answer="late answer", plan_version=1
    )
    assert result.status == "retryable"
    assert result.reason is not None and "AccountExecutionBlockedError" in result.reason

    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        run = await session.get(ExecutionRun, fixture.run_id)
    assert task is not None and task.status == "running" and task.final_answer is None
    assert run is not None and run.status == "running"


async def test_checkpoint_write_is_blocked_after_disable(
    session_factory: async_sessionmaker[AsyncSession],
    checkpoint_manager: CheckpointManager,
) -> None:
    fixture = await _run_fixture(session_factory, "checkpoint gate")
    await _disable(session_factory, fixture.user_id)

    saver = checkpoint_manager.fenced(
        run_id=fixture.run_id,
        thread_id=fixture.thread_id,
        fence=fixture.fence,
    )
    checkpoint = empty_checkpoint()
    checkpoint["channel_values"] = {"value": 1}
    checkpoint["channel_versions"] = {"value": 1}
    with pytest.raises(CheckpointFenceError):
        await saver.aput(
            {"configurable": {"thread_id": fixture.thread_id, "checkpoint_ns": ""}},
            checkpoint,
            {"source": "loop", "step": 0},
            {"value": 1},
        )


async def test_recovery_candidates_exclude_disabled_accounts(
    session_factory: async_sessionmaker[AsyncSession],
    gate_settings: Settings,
) -> None:
    fixture = await _run_fixture(session_factory, "recovery filter")
    await _disable(session_factory, fixture.user_id)
    async with session_factory() as session:
        await session.execute(
            text(
                "UPDATE execution_runs SET lease_expires_at = clock_timestamp() "
                "- interval '5 seconds' WHERE id = :id"
            ),
            {"id": fixture.run_id},
        )
        await session.commit()

    recovery = RecoveryService(
        settings=gate_settings,
        session_factory=session_factory,
        instance_id="gate-recovery",
        approvals=object(),  # type: ignore[arg-type]
        admission=object(),  # type: ignore[arg-type]
    )
    async with session_factory() as session:
        rows = list((await session.execute(recovery._actionable_leased_candidates())).all())
    assert fixture.run_id not in {row[0] for row in rows}


async def test_disable_during_tool_execution_keeps_result_unknown_and_cancels(
    session_factory: async_sessionmaker[AsyncSession],
    gate_settings: Settings,
) -> None:
    import asyncio

    from pydantic import BaseModel, ConfigDict
    from sqlalchemy import select

    from app.models.tool_call import ToolCall
    from app.models.tool_result import ToolResult
    from app.services.account_lifecycle_jobs import AccountLifecycleJobService
    from app.tools.base import BaseTool
    from app.tools.registry import ToolRegistry
    from app.tools.schemas import ToolContext, ToolDefinition
    from app.tools.schemas import ToolResult as ToolResultValue

    class _EmptyParams(BaseModel):
        model_config = ConfigDict(extra="forbid")

    class _BlockingTool(BaseTool):
        parameter_model = _EmptyParams

        def __init__(self) -> None:
            self.started = asyncio.Event()
            self.release = asyncio.Event()
            self._definition = ToolDefinition(
                name="blocking_tool",
                description="阻塞测试工具",
                parameters_schema=_EmptyParams.model_json_schema(),
                risk_level="low",
                requires_approval=False,
                supports_idempotency=True,
                timeout_seconds=30,
            )

        @property
        def definition(self) -> ToolDefinition:
            return self._definition

        async def execute(self, params: BaseModel, context: ToolContext) -> ToolResultValue:
            self.started.set()
            await self.release.wait()
            return ToolResultValue(outcome="succeeded", data={"ok": True})

    fixture = await _run_fixture(session_factory, "during tool")
    tool = _BlockingTool()
    service = ToolExecutionService(
        session_factory=session_factory,
        registry=ToolRegistry([tool]),
        policy=ToolExecutionPolicy(),
    )
    context = ToolExecutionContext(
        task_id=fixture.task_id,
        run_id=fixture.run_id,
        user_id=fixture.user_id,
        step_logical_id="step-tool",
    )
    prepared = await service.prepare_call(
        PlannedToolCall(logical_call_id="tool-1", tool_name="blocking_tool", arguments={}),
        context=context,
        fence=fixture.fence,
    )
    execution = asyncio.create_task(
        service.execute_prepared(prepared, context=context, fence=fixture.fence)
    )
    await asyncio.wait_for(tool.started.wait(), timeout=5)

    await _disable(session_factory, fixture.user_id)
    stats = await AccountLifecycleJobService(
        session_factory=session_factory,
        settings=gate_settings,
        owner=f"gate-tool-{uuid.uuid4()}",
    ).run(apply=True)
    assert stats.tasks_cancelled == 1

    tool.release.set()
    with pytest.raises(AccountExecutionBlockedError):
        await asyncio.wait_for(execution, timeout=10)

    async with session_factory() as session:
        task = await session.get(Task, fixture.task_id)
        run = await session.get(ExecutionRun, fixture.run_id)
        call = (
            await session.execute(select(ToolCall).where(ToolCall.run_id == fixture.run_id))
        ).scalar_one()
        results = list(
            (await session.execute(select(ToolResult).where(ToolResult.tool_call_id == call.id)))
            .scalars()
            .all()
        )
    assert task is not None and task.status == "cancelled"
    assert run is not None and run.status == "cancelled"
    assert call.status == "uncertain"
    assert len(results) == 1
    assert results[0].outcome == "uncertain"
    assert results[0].error_type == "account_disabled"


async def test_temporary_credential_lock_does_not_block_execution(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from sqlalchemy import update

    from app.models.user import User

    claimed = await _pending_claimed(session_factory)
    async with session_factory() as session:
        await session.execute(
            update(User).where(User.id == claimed.user_id).values(status="locked")
        )
        await session.commit()

    assert await RunStateService(session_factory).begin_execution(claimed) is True
    async with session_factory() as session:
        run = await session.get(ExecutionRun, claimed.run_id)
    assert run is not None and run.status == "running"
