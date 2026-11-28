"""execution 节点：选择一个就绪步骤并准备工具调用；不直接执行外部工具。"""

from __future__ import annotations

import uuid
from typing import Any

from app.agent.budget import step_budget_reason
from app.agent.errors import LeaseLostError
from app.agent.nodes.common import failed_observation, failure_update, tool_summary
from app.agent.nodes.context import GraphServices
from app.agent.plan import build_planned_logical_call_id
from app.agent.plan_store import StepSnapshot
from app.core.exceptions import InvalidStateError, LeaseConflictError, NotFoundError
from app.core.execution_errors import BudgetExceededError, DeadlineExceededError
from app.services.tool_execution import PlannedToolCall
from app.tools.exceptions import (
    ToolApprovalRequired,
    ToolBudgetExceeded,
    ToolConcurrentExecution,
    ToolIdempotencyConflict,
    ToolPolicyViolation,
)


async def execution_node(services: GraphServices, state: Any) -> dict[str, Any]:
    services.raise_if_shutdown()
    await services.plan_store.check_active(services.identity)

    reason = step_budget_reason(state, services.limits)
    if reason is not None:
        return failure_update(reason, stage_outcome="budget_exhausted")

    try:
        await services.budget.assert_not_expired("execution")
    except DeadlineExceededError:
        return failure_update("deadline_exceeded:execution", stage_outcome="deadline_exceeded")

    plan_version = int(state.get("plan_version") or 0)
    if plan_version < 1:
        return failure_update("plan_version_missing", stage_outcome="invalid_plan")

    latest_version = await services.plan_store.latest_plan_version(services.identity)
    if latest_version > plan_version:
        return {
            "plan": None,
            "pending_steps": [],
            "plan_version": latest_version,
            "plan_origin": None,
            "verification_result": None,
            "failure_reason": None,
            "stage_outcome": None,
            "current_step_id": None,
            "current_step_uuid": None,
            "current_logical_call_id": None,
            "current_tool_call_id": None,
            "tool_response": None,
            "next_action": "planning",
        }

    try:
        selection = await services.plan_store.claim_next_step(
            services.identity,
            plan_version=plan_version,
            max_steps=services.limits.max_steps,
        )
    except BudgetExceededError as exc:
        return failure_update(
            f"budget_exceeded:{exc.scope}:execution",
            stage_outcome="budget_exhausted",
        )
    if selection.step is None:
        # 所有终态或失败/数据不一致都交给确定性 Verifier 诊断，由它决定
        # 是否可重规划、预算耗尽或受控失败；execution 不自行伪造成功/失败结论。
        return {
            "stage_outcome": None,
            "failure_reason": None,
            "current_step_id": None,
            "current_step_uuid": None,
            "current_logical_call_id": None,
            "current_tool_call_id": None,
            "tool_response": None,
            "next_action": "verify",
        }

    step = selection.step
    update: dict[str, Any] = {
        "current_step_id": step.logical_id,
        "current_step_uuid": str(step.id),
        "current_logical_call_id": None,
        "current_tool_call_id": None,
        "tool_response": None,
        "next_action": "observation",
    }
    if not selection.resumed:
        update["step_count"] = int(state.get("step_count", 0)) + 1

    if step.tool_name is None:
        # 纯推理步骤由 observation 依据持久化的步骤状态完成，不伪造工具结果。
        return update

    logical_id = build_planned_logical_call_id(
        run_id=str(services.identity.run_id),
        plan_version=plan_version,
        step_logical_id=step.logical_id,
    )
    try:
        prepared = await services.tool_execution.prepare_call(
            PlannedToolCall(
                logical_call_id=logical_id,
                tool_name=step.tool_name,
                arguments=step.tool_args,
            ),
            context=services.tool_context(
                step_logical_id=step.logical_id,
                step_id=step.id,
                plan_version=plan_version,
            ),
            fence=services.identity.fence,
            limits=services.tool_limits,
        )
    except (LeaseConflictError, NotFoundError) as exc:
        raise LeaseLostError(f"execution lost before tool preparation: {exc}") from exc
    except DeadlineExceededError:
        return failure_update("deadline_exceeded:tool_prepare", stage_outcome="deadline_exceeded")
    except ToolBudgetExceeded as exc:
        if exc.scope == "run":
            return failure_update(
                "budget_exceeded:max_tool_calls", stage_outcome="budget_exhausted"
            )
        await _fail_step(services, step, f"tool_budget_exceeded:{exc.scope}")
        return failure_update(
            "budget_exceeded:max_tool_calls_per_step",
            observations=[failed_observation(step, "单步骤工具调用次数超限")],
            stage_failed=False,
            next_action="execute",
        )
    except (
        ToolConcurrentExecution,
        ToolIdempotencyConflict,
        ToolApprovalRequired,
        ToolPolicyViolation,
        InvalidStateError,
    ) as exc:
        await _fail_step(services, step, f"{type(exc).__name__}: {exc}")
        return failure_update(
            f"tool_prepare_failed:{type(exc).__name__}:{exc}",
            observations=[failed_observation(step, str(exc))],
            stage_failed=False,
            next_action="execute",
        )

    update["current_logical_call_id"] = logical_id
    update["current_tool_call_id"] = str(prepared.tool_call_id)
    if prepared.terminal is not None:
        update["tool_response"] = tool_summary(prepared.terminal)
        update["next_action"] = "observation"
    elif prepared.requires_approval:
        update["next_action"] = "approval"
    else:
        update["next_action"] = "tool_dispatch"
    return update


async def _fail_step(services: GraphServices, step: StepSnapshot, reason: str) -> None:
    try:
        await services.plan_store.mark_step_failed(services.identity, step.id, error_message=reason)
    except (InvalidStateError, NotFoundError):
        # 步骤可能已被其他路径终结；不覆盖既有终态。
        return


def parse_step_uuid(value: object) -> uuid.UUID | None:
    if not isinstance(value, str):
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None
