"""计划持久化、幂等复用与步骤状态转换的真实 PostgreSQL 测试。"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.errors import LeaseLostError, PlanPersistenceConflictError
from app.agent.plan import ExecutionPlan, PlanStep
from app.agent.plan_store import PlanIdentity, PlanStore
from app.core.exceptions import InvalidStateError
from app.models.execution_step import ExecutionStep
from app.models.task_event import TaskEvent
from app.repositories.execution_run import LeaseFence
from tests.integration.test_agent_graph_db import _create_run


def _plan(*, name: str = "计算") -> ExecutionPlan:
    return ExecutionPlan(
        steps=[
            PlanStep(
                id="one",
                name=name,
                description="第一步",
                tool_name="calculator",
                tool_args={"expression": "1+1"},
                completion_criteria=["得到结果"],
            ),
            PlanStep(
                id="two",
                name="第二步",
                description="第二步",
                tool_name="get_current_time",
                tool_args={"timezone": "UTC"},
                depends_on=["one"],
                completion_criteria=["得到时间"],
            ),
        ],
        acceptance_criteria=["完成"],
    )


def _identity(fixture) -> PlanIdentity:
    return PlanIdentity(
        task_id=fixture.task_id,
        run_id=fixture.run_id,
        user_id=fixture.user_id,
        fence=fixture.fence,
    )


async def _count(session_factory: async_sessionmaker[AsyncSession], statement) -> int:
    async with session_factory() as session:
        return int((await session.execute(statement)).scalar_one())


async def test_persist_plan_is_transactional_and_idempotent(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="计划幂等")
    store = PlanStore(session_factory)
    identity = _identity(fixture)
    plan = _plan()

    first = await store.persist_plan(identity, plan, plan_version=1)
    second = await store.persist_plan(identity, plan, plan_version=1)

    assert [step.id for step in first] == [step.id for step in second]
    assert [step.logical_id for step in first] == ["one", "two"]
    assert first[1].depends_on == (first[0].id,)
    step_count = await _count(
        session_factory,
        select(func.count())
        .select_from(ExecutionStep)
        .where(ExecutionStep.run_id == fixture.run_id),
    )
    assert step_count == 2
    event_count = await _count(
        session_factory,
        select(func.count())
        .select_from(TaskEvent)
        .where(
            TaskEvent.run_id == fixture.run_id,
            TaskEvent.event_type == "plan_created",
        ),
    )
    assert event_count == 1


async def test_persist_same_version_with_different_plan_is_rejected(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="计划冲突")
    store = PlanStore(session_factory)
    identity = _identity(fixture)
    await store.persist_plan(identity, _plan(name="原计划"), plan_version=1)

    with pytest.raises(PlanPersistenceConflictError):
        await store.persist_plan(identity, _plan(name="不同计划"), plan_version=1)

    changed_acceptance = _plan().model_copy(update={"acceptance_criteria": ["不同的验收标准"]})
    with pytest.raises(PlanPersistenceConflictError):
        await store.persist_plan(identity, changed_acceptance, plan_version=1)


async def test_persist_plan_requires_current_fence(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="计划 fence")
    store = PlanStore(session_factory)
    stale = PlanIdentity(
        task_id=fixture.task_id,
        run_id=fixture.run_id,
        user_id=fixture.user_id,
        fence=LeaseFence(owner=fixture.fence.owner, generation=fixture.fence.generation + 1),
    )
    with pytest.raises(LeaseLostError):
        await store.persist_plan(stale, _plan(), plan_version=1)


async def test_load_latest_plan_reconstructs_acceptance_criteria(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="计划重建")
    store = PlanStore(session_factory)
    identity = _identity(fixture)
    await store.persist_plan(identity, _plan(), plan_version=1)

    loaded = await store.load_latest_plan(identity)
    assert loaded is not None
    version, plan, steps = loaded
    assert version == 1
    assert plan.acceptance_criteria == ["完成"]
    assert [step.logical_id for step in steps] == ["one", "two"]
    assert steps[1].depends_on == (steps[0].id,)


async def test_step_state_transitions_are_fenced_and_monotonic(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    fixture = await _create_run(session_factory, objective="步骤状态")
    store = PlanStore(session_factory)
    identity = _identity(fixture)
    steps = await store.persist_plan(identity, _plan(), plan_version=1)

    selection = await store.claim_next_step(identity, plan_version=1)
    assert selection.step is not None
    assert selection.step.logical_id == "one"
    assert selection.step.status == "running"

    failed = await store.mark_step_failed(identity, selection.step.id, error_message="tool failed")
    assert failed.status == "failed"
    with pytest.raises(InvalidStateError):
        await store.mark_step_completed(identity, selection.step.id, output_data=None)

    # 依赖失败步骤的后继在下次选择时被跳过，而不是被执行。
    second = await store.claim_next_step(identity, plan_version=1)
    assert second.step is None
    assert second.failure_reason == "step_failed:one"
    stored = await store.load_steps(identity, plan_version=1)
    assert [step.status for step in stored] == ["failed", "skipped"]
    assert steps[0].id == selection.step.id
