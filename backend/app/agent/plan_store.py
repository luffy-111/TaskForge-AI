"""计划持久化与 DAG 步骤状态服务（Batch 03-B）。

``execution_steps`` 是步骤执行状态的事实来源；State 只保存摘要。所有写入都在
短事务中完成：先锁定 Run 行并校验 owner/generation/租约，再修改步骤并追加事件。
计划只有通过 PlanValidator 后才会持久化；重复写入同一 plan_version 时复用既有
步骤，绝不为同一逻辑步骤创建重复行。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.errors import PlanPersistenceConflictError
from app.agent.fencing import LockedRun, lock_run_fenced
from app.agent.plan import ExecutionPlan, PlanStep
from app.core.exceptions import InvalidStateError, NotFoundError
from app.core.execution_errors import BudgetExceededError
from app.models.execution_step import ExecutionStep
from app.models.tool_call import ToolCall as ToolCallModel
from app.models.tool_result import ToolResult as ToolResultModel
from app.repositories.execution_run import LeaseFence
from app.repositories.execution_step import ExecutionStepRepository
from app.repositories.task_event import TaskEventRepository

TERMINAL_STEP_STATUSES = ("completed", "failed", "skipped")
MAX_STEP_OUTPUT_BYTES = 64 * 1024
MAX_STEP_ERROR_CHARS = 4000


@dataclass(frozen=True)
class PlanIdentity:
    task_id: uuid.UUID
    run_id: uuid.UUID
    user_id: uuid.UUID
    fence: LeaseFence


@dataclass(frozen=True)
class StepSnapshot:
    id: uuid.UUID
    run_id: uuid.UUID
    logical_id: str
    plan_version: int
    step_index: int
    step_type: str
    name: str
    description: str
    status: str
    tool_name: str | None
    tool_args: dict[str, Any]
    depends_on: tuple[uuid.UUID, ...]
    depends_on_logical: tuple[str, ...]
    completion_criteria: tuple[str, ...]
    acceptance_criteria: tuple[str, ...]
    attempt_count: int
    output_data: dict[str, Any] | None
    error_message: str | None


@dataclass(frozen=True)
class StepSelection:
    step: StepSnapshot | None
    resumed: bool
    all_terminal: bool
    failure_reason: str | None


@dataclass(frozen=True)
class ToolOutcomeSnapshot:
    tool_call_id: uuid.UUID
    logical_call_id: str
    tool_name: str
    status: str
    outcome: str | None
    attempt_number: int | None
    data: dict[str, Any] | None
    error_type: str | None
    error_message: str | None
    tool_result_id: uuid.UUID | None = None


def _bounded_output(data: dict[str, Any] | None) -> dict[str, Any] | None:
    if data is None:
        return None
    try:
        encoded = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
    except (TypeError, ValueError):
        return {"truncated": True, "reason": "unserializable_output"}
    if len(encoded) <= MAX_STEP_OUTPUT_BYTES:
        return data
    return {"truncated": True, "original_bytes": len(encoded)}


def _truncate_error(message: str | None) -> str | None:
    if message is None:
        return None
    return message[:MAX_STEP_ERROR_CHARS]


def _input_dict(step: ExecutionStep) -> dict[str, Any]:
    value = step.input_data
    return dict(value) if isinstance(value, dict) else {}


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _snapshot(step: ExecutionStep) -> StepSnapshot:
    data = _input_dict(step)
    tool_args = data.get("tool_args")
    return StepSnapshot(
        id=step.id,
        run_id=step.run_id,
        logical_id=step.logical_id,
        plan_version=step.plan_version,
        step_index=step.step_index,
        step_type=step.step_type,
        name=step.name,
        description=step.description or step.name,
        status=step.status,
        tool_name=data.get("tool_name") if isinstance(data.get("tool_name"), str) else None,
        tool_args=dict(tool_args) if isinstance(tool_args, dict) else {},
        depends_on=tuple(step.depends_on or ()),
        depends_on_logical=tuple(_string_list(data.get("depends_on_logical"))),
        completion_criteria=tuple(_string_list(data.get("completion_criteria"))),
        acceptance_criteria=tuple(_string_list(data.get("acceptance_criteria"))),
        attempt_count=step.attempt_count,
        output_data=dict(step.output_data) if isinstance(step.output_data, dict) else None,
        error_message=step.error_message,
    )


def _plan_signature(plan: ExecutionPlan) -> str:
    payload = {
        "acceptance_criteria": list(plan.acceptance_criteria),
        "steps": [step.model_dump(mode="json") for step in plan.steps],
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _snapshot_signature(steps: list[StepSnapshot]) -> str:
    payload = {
        "acceptance_criteria": list(steps[0].acceptance_criteria) if steps else [],
        "steps": [
            {
                "id": step.logical_id,
                "name": step.name,
                "description": step.description,
                "tool_name": step.tool_name,
                "tool_args": step.tool_args,
                "depends_on": list(step.depends_on_logical),
                "completion_criteria": list(step.completion_criteria),
            }
            for step in steps
        ],
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def reconstruct_plan(steps: list[StepSnapshot]) -> ExecutionPlan:
    if not steps:
        raise InvalidStateError("Run has no persisted plan steps")
    acceptance = list(steps[0].acceptance_criteria)
    if not acceptance:
        raise InvalidStateError("Persisted plan is missing acceptance criteria")
    ordered = sorted(steps, key=lambda item: item.step_index)
    return ExecutionPlan(
        steps=[
            PlanStep(
                id=step.logical_id,
                name=step.name,
                description=step.description,
                tool_name=step.tool_name,
                tool_args=step.tool_args,
                depends_on=list(step.depends_on_logical),
                completion_criteria=list(step.completion_criteria),
            )
            for step in ordered
        ],
        acceptance_criteria=acceptance,
    )


class PlanStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    # ------------------------------------------------------------------ reads
    async def check_active(self, identity: PlanIdentity) -> None:
        async with self._session_factory() as session:
            await lock_run_fenced(
                session,
                run_id=identity.run_id,
                task_id=identity.task_id,
                user_id=identity.user_id,
                fence=identity.fence,
            )
            await session.rollback()

    async def latest_plan_version(self, identity: PlanIdentity) -> int:
        async with self._session_factory() as session:
            await lock_run_fenced(
                session,
                run_id=identity.run_id,
                task_id=identity.task_id,
                user_id=identity.user_id,
                fence=identity.fence,
            )
            version = (
                await session.execute(
                    select(func.max(ExecutionStep.plan_version)).where(
                        ExecutionStep.run_id == identity.run_id
                    )
                )
            ).scalar_one_or_none()
            await session.rollback()
        return int(version or 0)

    async def load_steps(
        self,
        identity: PlanIdentity,
        *,
        plan_version: int | None = None,
        for_update: bool = False,
    ) -> list[StepSnapshot]:
        async with self._session_factory() as session:
            await lock_run_fenced(
                session,
                run_id=identity.run_id,
                task_id=identity.task_id,
                user_id=identity.user_id,
                fence=identity.fence,
            )
            steps = await ExecutionStepRepository(session).list_for_run(
                identity.run_id,
                plan_version=plan_version,
                for_update=for_update,
            )
            snapshots = [_snapshot(step) for step in steps]
            await session.rollback()
            return snapshots

    async def load_latest_plan(
        self, identity: PlanIdentity
    ) -> tuple[int, ExecutionPlan, list[StepSnapshot]] | None:
        version = await self.latest_plan_version(identity)
        if version == 0:
            return None
        steps = await self.load_steps(identity, plan_version=version)
        return version, reconstruct_plan(steps), steps

    async def get_step(self, identity: PlanIdentity, step_id: uuid.UUID) -> StepSnapshot:
        async with self._session_factory() as session:
            await lock_run_fenced(
                session,
                run_id=identity.run_id,
                task_id=identity.task_id,
                user_id=identity.user_id,
                fence=identity.fence,
            )
            step = await ExecutionStepRepository(session).get_by_id(step_id)
            if step is None or step.run_id != identity.run_id:
                raise NotFoundError("Execution step not found for this run")
            snapshot = _snapshot(step)
            await session.rollback()
            return snapshot

    # ------------------------------------------------------------- persistence
    async def persist_plan(
        self,
        identity: PlanIdentity,
        plan: ExecutionPlan,
        *,
        plan_version: int,
    ) -> list[StepSnapshot]:
        if plan_version < 1:
            raise ValueError("plan_version 必须 >= 1")

        async with self._session_factory() as session:
            await lock_run_fenced(
                session,
                run_id=identity.run_id,
                task_id=identity.task_id,
                user_id=identity.user_id,
                fence=identity.fence,
            )
            repository = ExecutionStepRepository(session)
            latest_version = int(
                (
                    await session.execute(
                        select(func.max(ExecutionStep.plan_version)).where(
                            ExecutionStep.run_id == identity.run_id
                        )
                    )
                ).scalar_one_or_none()
                or 0
            )
            existing_models = await repository.list_for_run(
                identity.run_id,
                plan_version=plan_version,
                for_update=True,
            )
            if existing_models:
                existing = [_snapshot(step) for step in existing_models]
                if _snapshot_signature(existing) != _plan_signature(plan):
                    await session.rollback()
                    raise PlanPersistenceConflictError("同一 plan_version 已存在不同计划，拒绝覆盖")
                await session.rollback()
                return existing

            # 版本推进只允许通过 persist_replan；这里只接受首个计划或已存在版本的
            # 幂等复用，绝不允许从旧 State 直接写入跳跃版本。
            if latest_version > 0:
                await session.rollback()
                raise PlanPersistenceConflictError(
                    "plan_version 已存在；新版本必须通过 Replanner 持久化"
                )
            if plan_version != 1:
                await session.rollback()
                raise PlanPersistenceConflictError("首个计划版本必须为 1")

            acceptance = await self._insert_plan_steps(
                session, identity=identity, plan=plan, plan_version=plan_version
            )

            await TaskEventRepository(session).append_run_event(
                run_id=identity.run_id,
                event_type="plan_created",
                event_source="agent",
                event_data={
                    "plan_version": plan_version,
                    "step_count": len(plan.steps),
                    "acceptance_criteria": acceptance,
                },
                fence=identity.fence,
            )
            try:
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                raise PlanPersistenceConflictError("计划持久化发生并发冲突") from exc
            return await self._reload_after_commit(identity, plan_version)

    async def persist_replan(
        self,
        identity: PlanIdentity,
        plan: ExecutionPlan,
        *,
        plan_version: int,
        previous_version: int,
    ) -> list[StepSnapshot]:
        """Create a new plan version and skip superseded pending steps atomically.

        Completed/failed historical steps and their tool evidence are never
        rewritten. A running old step is a data inconsistency and aborts the
        replan instead of being silently skipped.
        """
        if plan_version < 2:
            raise ValueError("replan plan_version 必须 >= 2")
        if previous_version < 1 or plan_version != previous_version + 1:
            raise ValueError("plan_version 必须严格等于 previous_version + 1")

        async with self._session_factory() as session:
            locked = await lock_run_fenced(
                session,
                run_id=identity.run_id,
                task_id=identity.task_id,
                user_id=identity.user_id,
                fence=identity.fence,
            )
            repository = ExecutionStepRepository(session)
            latest_version = int(
                (
                    await session.execute(
                        select(func.max(ExecutionStep.plan_version)).where(
                            ExecutionStep.run_id == identity.run_id
                        )
                    )
                ).scalar_one_or_none()
                or 0
            )
            existing_models = await repository.list_for_run(
                identity.run_id,
                plan_version=plan_version,
                for_update=True,
            )
            if existing_models:
                existing = [_snapshot(step) for step in existing_models]
                if _snapshot_signature(existing) != _plan_signature(plan):
                    await session.rollback()
                    raise PlanPersistenceConflictError("同一 plan_version 已存在不同计划，拒绝覆盖")
                await session.rollback()
                return existing
            if latest_version != previous_version:
                await session.rollback()
                raise PlanPersistenceConflictError("重规划版本与当前有效版本不一致，拒绝写入")

            old_steps = await repository.list_for_run(identity.run_id, for_update=True)
            for step in old_steps:
                if step.plan_version >= plan_version:
                    continue
                if step.status == "running":
                    await session.rollback()
                    raise InvalidStateError("旧计划仍存在 running 步骤，拒绝重规划")
                if step.status == "pending":
                    step.status = "skipped"
                    step.completed_at = locked.db_now
                    step.updated_at = locked.db_now
                    step.error_message = "superseded_by_replan"
                    await TaskEventRepository(session).append_run_event(
                        run_id=identity.run_id,
                        event_type="step_skipped",
                        event_source="agent",
                        event_data={
                            "step_id": str(step.id),
                            "logical_id": step.logical_id,
                            "plan_version": step.plan_version,
                            "reason": "superseded_by_replan",
                        },
                        fence=identity.fence,
                    )

            acceptance = await self._insert_plan_steps(
                session, identity=identity, plan=plan, plan_version=plan_version
            )
            await TaskEventRepository(session).append_run_event(
                run_id=identity.run_id,
                event_type="plan_updated",
                event_source="agent",
                event_data={
                    "plan_version": plan_version,
                    "previous_version": previous_version,
                    "step_count": len(plan.steps),
                    "acceptance_criteria": acceptance,
                    "replan_count": locked.run.replan_count,
                },
                fence=identity.fence,
            )
            try:
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                raise PlanPersistenceConflictError("重规划持久化发生并发冲突") from exc
            return await self._reload_after_commit(identity, plan_version)

    async def _insert_plan_steps(
        self,
        session: AsyncSession,
        *,
        identity: PlanIdentity,
        plan: ExecutionPlan,
        plan_version: int,
    ) -> list[str]:
        repository = ExecutionStepRepository(session)
        step_ids = {step.id: uuid.uuid4() for step in plan.steps}
        acceptance = list(plan.acceptance_criteria)
        for index, step in enumerate(plan.steps):
            input_data: dict[str, Any] = {
                "execution_type": step.execution_type,
                "tool_name": step.tool_name,
                "tool_args": step.tool_args,
                "completion_criteria": list(step.completion_criteria),
                "depends_on_logical": list(step.depends_on),
            }
            if index == 0:
                input_data["acceptance_criteria"] = acceptance
            await repository.create(
                run_id=identity.run_id,
                step_id=step_ids[step.id],
                logical_id=step.id,
                plan_version=plan_version,
                step_index=index,
                step_type=step.execution_type,
                name=step.name,
                description=step.description,
                status="pending",
                input_data=input_data,
                depends_on=[step_ids[dependency] for dependency in step.depends_on],
            )
        return acceptance

    async def _reload_after_commit(
        self, identity: PlanIdentity, plan_version: int
    ) -> list[StepSnapshot]:
        return await self.load_steps(identity, plan_version=plan_version)

    # ------------------------------------------------------- step transitions
    async def claim_next_step(
        self,
        identity: PlanIdentity,
        *,
        plan_version: int,
        max_steps: int | None = None,
    ) -> StepSelection:
        async with self._session_factory() as session:
            locked = await lock_run_fenced(
                session,
                run_id=identity.run_id,
                task_id=identity.task_id,
                user_id=identity.user_id,
                fence=identity.fence,
            )
            repository = ExecutionStepRepository(session)
            models = await repository.list_for_run(
                identity.run_id,
                plan_version=plan_version,
                for_update=True,
            )
            if not models:
                await session.rollback()
                return StepSelection(
                    step=None,
                    resumed=False,
                    all_terminal=False,
                    failure_reason="plan_steps_missing",
                )
            by_id = {step.id: step for step in models}
            await self._propagate_failures(session, identity, locked, models, by_id)

            models.sort(key=lambda step: step.step_index)
            running = [step for step in models if step.status == "running"]
            if running:
                chosen = running[0]
                snapshot = _snapshot(chosen)
                await session.commit()
                return StepSelection(
                    step=snapshot, resumed=True, all_terminal=False, failure_reason=None
                )

            ready = [
                step
                for step in models
                if step.status == "pending"
                and all(
                    by_id[dependency].status == "completed"
                    for dependency in (step.depends_on or ())
                    if dependency in by_id
                )
                and all(dependency in by_id for dependency in (step.depends_on or ()))
            ]
            if ready:
                if max_steps is not None:
                    executed = int(
                        (
                            await session.execute(
                                select(func.count())
                                .select_from(ExecutionStep)
                                .where(
                                    ExecutionStep.run_id == identity.run_id,
                                    ExecutionStep.started_at.is_not(None),
                                )
                            )
                        ).scalar_one()
                    )
                    if executed >= max_steps:
                        await session.rollback()
                        raise BudgetExceededError(
                            f"step budget exhausted ({executed}/{max_steps})",
                            scope="steps",
                        )
                chosen = ready[0]
                chosen.status = "running"
                chosen.attempt_count += 1
                chosen.started_at = chosen.started_at or locked.db_now
                chosen.last_attempt_at = locked.db_now
                chosen.updated_at = locked.db_now
                chosen.error_message = None
                await TaskEventRepository(session).append_run_event(
                    run_id=identity.run_id,
                    event_type="step_started",
                    event_source="agent",
                    event_data={
                        "step_id": str(chosen.id),
                        "logical_id": chosen.logical_id,
                        "plan_version": plan_version,
                        "attempt_count": chosen.attempt_count,
                    },
                    fence=identity.fence,
                )
                snapshot = _snapshot(chosen)
                await session.commit()
                return StepSelection(
                    step=snapshot, resumed=False, all_terminal=False, failure_reason=None
                )

            failed = [step for step in models if step.status in ("failed", "skipped")]
            all_terminal = all(step.status in TERMINAL_STEP_STATUSES for step in models)
            failure_reason: str | None = None
            if failed:
                failure_reason = f"step_failed:{failed[0].logical_id}"
            elif not all_terminal:
                failure_reason = "no_ready_step"
            await session.commit()
            return StepSelection(
                step=None,
                resumed=False,
                all_terminal=all_terminal and not failed,
                failure_reason=failure_reason,
            )

    async def _propagate_failures(
        self,
        session: AsyncSession,
        identity: PlanIdentity,
        locked: LockedRun,
        models: list[ExecutionStep],
        by_id: dict[uuid.UUID, ExecutionStep],
    ) -> None:
        changed = True
        while changed:
            changed = False
            for step in models:
                if step.status != "pending":
                    continue
                dependencies = [by_id[item] for item in (step.depends_on or ()) if item in by_id]
                if any(item.status in ("failed", "skipped") for item in dependencies):
                    step.status = "skipped"
                    step.completed_at = locked.db_now
                    step.updated_at = locked.db_now
                    step.error_message = "依赖步骤未成功完成，已跳过"
                    changed = True
                    await TaskEventRepository(session).append_run_event(
                        run_id=identity.run_id,
                        event_type="step_skipped",
                        event_source="agent",
                        event_data={
                            "step_id": str(step.id),
                            "logical_id": step.logical_id,
                            "reason": "dependency_failed",
                        },
                        fence=identity.fence,
                    )

    async def mark_step_completed(
        self,
        identity: PlanIdentity,
        step_id: uuid.UUID,
        *,
        output_data: dict[str, Any] | None,
    ) -> StepSnapshot:
        return await self._finish_step(
            identity,
            step_id,
            new_status="completed",
            output_data=output_data,
            error_message=None,
        )

    async def mark_step_failed(
        self,
        identity: PlanIdentity,
        step_id: uuid.UUID,
        *,
        error_message: str,
        output_data: dict[str, Any] | None = None,
    ) -> StepSnapshot:
        return await self._finish_step(
            identity,
            step_id,
            new_status="failed",
            output_data=output_data,
            error_message=error_message,
        )

    async def _finish_step(
        self,
        identity: PlanIdentity,
        step_id: uuid.UUID,
        *,
        new_status: Literal["completed", "failed"],
        output_data: dict[str, Any] | None,
        error_message: str | None,
    ) -> StepSnapshot:
        async with self._session_factory() as session:
            locked = await lock_run_fenced(
                session,
                run_id=identity.run_id,
                task_id=identity.task_id,
                user_id=identity.user_id,
                fence=identity.fence,
            )
            step = await ExecutionStepRepository(session).get_by_id(step_id, for_update=True)
            if step is None or step.run_id != identity.run_id:
                raise NotFoundError("Execution step not found for this run")
            if step.status == new_status:
                snapshot = _snapshot(step)
                await session.rollback()
                return snapshot
            if step.status != "running":
                raise InvalidStateError(
                    f"步骤 {step.logical_id} 不能从 {step.status} 转为 {new_status}"
                )

            step.status = new_status
            step.output_data = _bounded_output(output_data)
            step.error_message = _truncate_error(error_message)
            step.completed_at = locked.db_now
            step.updated_at = locked.db_now
            await TaskEventRepository(session).append_run_event(
                run_id=identity.run_id,
                event_type="step_completed" if new_status == "completed" else "step_failed",
                event_source="agent",
                event_data={
                    "step_id": str(step.id),
                    "logical_id": step.logical_id,
                    "attempt_count": step.attempt_count,
                    "error_message": _truncate_error(error_message),
                },
                fence=identity.fence,
            )
            snapshot = _snapshot(step)
            await session.commit()
            return snapshot

    # --------------------------------------------------------- tool evidence
    async def latest_tool_outcome(
        self, identity: PlanIdentity, step_id: uuid.UUID
    ) -> ToolOutcomeSnapshot | None:
        async with self._session_factory() as session:
            await lock_run_fenced(
                session,
                run_id=identity.run_id,
                task_id=identity.task_id,
                user_id=identity.user_id,
                fence=identity.fence,
            )
            call = (
                await session.execute(
                    select(ToolCallModel)
                    .where(
                        ToolCallModel.run_id == identity.run_id,
                        ToolCallModel.step_id == step_id,
                    )
                    .order_by(ToolCallModel.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if call is None:
                await session.rollback()
                return None
            result = (
                await session.execute(
                    select(ToolResultModel)
                    .where(ToolResultModel.tool_call_id == call.id)
                    .order_by(ToolResultModel.attempt_number.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            snapshot = ToolOutcomeSnapshot(
                tool_call_id=call.id,
                logical_call_id=call.logical_call_id,
                tool_name=call.tool_name,
                status=call.status,
                outcome=result.outcome if result is not None else None,
                attempt_number=result.attempt_number if result is not None else None,
                data=(
                    dict(result.output_data)
                    if result is not None and isinstance(result.output_data, dict)
                    else None
                ),
                error_type=result.error_type if result is not None else None,
                error_message=result.error_message if result is not None else None,
                tool_result_id=result.id if result is not None else None,
            )
            await session.rollback()
            return snapshot

    async def count_tool_calls(
        self, identity: PlanIdentity, *, step_id: uuid.UUID | None = None
    ) -> int:
        async with self._session_factory() as session:
            await lock_run_fenced(
                session,
                run_id=identity.run_id,
                task_id=identity.task_id,
                user_id=identity.user_id,
                fence=identity.fence,
            )
            stmt = (
                select(func.count())
                .select_from(ToolCallModel)
                .where(ToolCallModel.run_id == identity.run_id)
            )
            if step_id is not None:
                stmt = stmt.where(ToolCallModel.step_id == step_id)
            count = int((await session.execute(stmt)).scalar_one())
            await session.rollback()
            return count
