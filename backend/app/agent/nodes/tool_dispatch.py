"""tool_dispatch 节点：在审批/fence 校验后执行已准备的计划工具调用。"""

from __future__ import annotations

from typing import Any

from app.agent.budget import tool_budget_reason
from app.agent.errors import LeaseLostError
from app.agent.nodes.common import failed_observation, failure_update, tool_summary
from app.agent.nodes.context import GraphServices
from app.agent.nodes.execution import parse_step_uuid
from app.core.exceptions import InvalidStateError, LeaseConflictError, NotFoundError
from app.services.tool_execution import PlannedToolCall
from app.tools.exceptions import (
    ToolApprovalRequired,
    ToolConcurrentExecution,
    ToolIdempotencyConflict,
    ToolPolicyViolation,
)


async def tool_dispatch_node(services: GraphServices, state: Any) -> dict[str, Any]:
    services.raise_if_shutdown()
    await services.plan_store.check_active(services.identity)

    reason = tool_budget_reason(state, services.limits)
    if reason is not None:
        return failure_update(reason)

    step_id = parse_step_uuid(state.get("current_step_uuid"))
    logical_call_id = state.get("current_logical_call_id")
    if step_id is None or not isinstance(logical_call_id, str):
        return failure_update("tool_call_context_missing")

    plan_version = int(state.get("plan_version") or 0)
    step = await services.plan_store.get_step(services.identity, step_id)
    if step.tool_name is None:
        return failure_update("tool_step_missing_tool")

    count = await services.plan_store.count_tool_calls(services.identity, step_id=step.id)
    if count > services.limits.max_tool_calls_per_step:
        await _fail_step(services, step_id, "tool_calls_per_step_exceeded")
        return failure_update(
            "budget_exceeded:max_tool_calls_per_step",
            observations=[failed_observation(step, "单步骤工具调用次数超限")],
            stage_failed=False,
            next_action="execute",
        )

    try:
        prepared = await services.tool_execution.prepare_call(
            PlannedToolCall(
                logical_call_id=logical_call_id,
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
        raise LeaseLostError(f"execution lost before tool dispatch: {exc}") from exc
    except (
        ToolConcurrentExecution,
        ToolIdempotencyConflict,
        ToolApprovalRequired,
        ToolPolicyViolation,
        InvalidStateError,
    ) as exc:
        await _fail_step(services, step.id, f"{type(exc).__name__}: {exc}")
        return failure_update(
            f"tool_dispatch_failed:{type(exc).__name__}:{exc}",
            observations=[failed_observation(step, str(exc))],
            stage_failed=False,
            next_action="execute",
        )

    if prepared.terminal is not None:
        response = prepared.terminal
    else:
        try:
            response = await services.tool_execution.execute_prepared(
                prepared,
                context=services.tool_context(
                    step_logical_id=step.logical_id,
                    step_id=step.id,
                    plan_version=plan_version,
                ),
                fence=services.identity.fence,
            )
        except (LeaseConflictError, NotFoundError) as exc:
            raise LeaseLostError(f"execution lost during tool dispatch: {exc}") from exc
        except (
            ToolConcurrentExecution,
            ToolIdempotencyConflict,
            ToolApprovalRequired,
            ToolPolicyViolation,
            InvalidStateError,
        ) as exc:
            await _fail_step(services, step.id, f"{type(exc).__name__}: {exc}")
            return failure_update(
                f"tool_execution_failed:{type(exc).__name__}:{exc}",
                observations=[failed_observation(step, str(exc))],
                stage_failed=False,
                next_action="execute",
            )

    summary = tool_summary(response)
    existing_ids = {
        str(item.get("tool_call_id"))
        for item in state.get("tool_calls", [])
        if isinstance(item, dict) and item.get("tool_call_id")
    }
    update: dict[str, Any] = {
        "tool_response": summary,
        "next_action": "observation",
    }
    if str(response.tool_call_id) not in existing_ids:
        update["tool_calls"] = [summary]
        update["tool_results"] = [summary]
    return update


async def _fail_step(services: GraphServices, step_id: Any, reason: str) -> None:
    try:
        await services.plan_store.mark_step_failed(services.identity, step_id, error_message=reason)
    except (InvalidStateError, NotFoundError):
        return
