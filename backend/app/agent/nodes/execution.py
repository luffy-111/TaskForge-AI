"""execution 节点：选择一个就绪步骤并准备工具调用；不直接执行外部工具。"""

from __future__ import annotations

import uuid
from typing import Any

from app.agent.budget import step_budget_reason
from app.agent.errors import LeaseLostError
from app.agent.nodes.common import (
    failed_observation,
    failure_update,
    tool_summary,
)
from app.agent.nodes.context import GraphServices
from app.agent.plan import build_planned_logical_call_id
from app.agent.plan_store import StepSnapshot
from app.core.exceptions import InvalidStateError, LeaseConflictError, NotFoundError
from app.services.tool_execution import PlannedToolCall
from app.tools.exceptions import (
    ToolApprovalRequired,
    ToolConcurrentExecution,
    ToolIdempotencyConflict,
    ToolPolicyViolation,
)


async def execution_node(services: GraphServices, state: Any) -> dict[str, Any]:
    services.raise_if_shutdown()
    await services.plan_store.check_active(services.identity)

    reason = step_budget_reason(state, services.limits)
    if reason is not None:
        return failure_update(reason)

    plan_version = int(state.get("plan_version") or 0)
    if plan_version < 1:
        return failure_update("plan_version_missing")

    selection = await services.plan_store.claim_next_step(
        services.identity, plan_version=plan_version
    )
    if selection.step is None:
        if selection.all_terminal:
            return {
                "stage_outcome": "completed",
                "failure_reason": None,
                "current_step_id": None,
                "current_step_uuid": None,
                "current_logical_call_id": None,
                "current_tool_call_id": None,
                "tool_response": None,
                "next_action": "finalize",
            }
        return failure_update(selection.failure_reason or "no_ready_step")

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
        )
    except (LeaseConflictError, NotFoundError) as exc:
        raise LeaseLostError(f"execution lost before tool preparation: {exc}") from exc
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
