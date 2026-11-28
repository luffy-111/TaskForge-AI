"""approval_gate 节点：持久化审批并 interrupt，恢复后只读取数据库决策。"""

from __future__ import annotations

from typing import Any

from langgraph.types import interrupt

from app.agent.errors import LeaseLostError
from app.agent.nodes.common import failure_update, tool_summary
from app.agent.nodes.context import GraphServices
from app.agent.nodes.execution import parse_step_uuid
from app.agent.plan_store import StepSnapshot
from app.core.exceptions import InvalidStateError, LeaseConflictError, NotFoundError
from app.core.execution_errors import DeadlineExceededError
from app.services.tool_execution import PlannedToolCall


async def approval_gate_node(services: GraphServices, state: Any) -> dict[str, Any]:
    services.raise_if_shutdown()
    await services.plan_store.check_active(services.identity)

    step_id = parse_step_uuid(state.get("current_step_uuid"))
    logical_call_id = state.get("current_logical_call_id")
    if step_id is None or not isinstance(logical_call_id, str):
        return failure_update("approval_context_missing", stage_outcome="execution_blocked")
    plan_version = int(state.get("plan_version") or 0)
    step = await services.plan_store.get_step(services.identity, step_id)
    if step.tool_name is None:
        return failure_update("approval_step_missing_tool", stage_outcome="execution_blocked")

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
            limits=services.tool_limits,
        )
    except (LeaseConflictError, NotFoundError) as exc:
        raise LeaseLostError(f"execution lost before approval gate: {exc}") from exc
    except DeadlineExceededError:
        return failure_update("deadline_exceeded:approval", stage_outcome="deadline_exceeded")

    if prepared.terminal is not None:
        return {
            "tool_response": tool_summary(prepared.terminal),
            "next_action": "observation",
        }
    if not prepared.requires_approval:
        return {"approval_request": None, "next_action": "tool_dispatch"}

    definition = services.registry.try_get(prepared.tool_name)
    if definition is None:
        return failure_update("approval_tool_missing", stage_outcome="execution_blocked")

    try:
        approval = await services.approvals.ensure_pending(
            services.identity,
            tool_call_id=prepared.tool_call_id,
            request_hash=prepared.request_hash,
            tool_name=prepared.tool_name,
            risk_level=definition.definition.risk_level,
            title=f"工具 {prepared.tool_name} 需要审批",
            description=step.description,
            step_logical_id=prepared.logical_call_id,
            deadline_at=services.deadline_at,
        )
    except DeadlineExceededError:
        return failure_update("deadline_exceeded:approval", stage_outcome="deadline_exceeded")
    except InvalidStateError as exc:
        return failure_update(f"approval_state_invalid:{exc}", stage_outcome="execution_blocked")

    if approval.status == "pending":
        interrupt(
            {
                "approval_id": str(approval.id),
                "tool_call_id": str(prepared.tool_call_id),
                "approval_type": approval.approval_type,
                "expires_at": approval.expires_at.isoformat(),
            }
        )
        # 恢复后节点从头执行；绝不相信 resume 值，只读取数据库中的真实决策。
        refreshed = await services.approvals.get_for_tool_call(
            run_id=services.identity.run_id,
            tool_call_id=prepared.tool_call_id,
            user_id=services.identity.user_id,
        )
        if refreshed is None:
            return failure_update(
                "approval_missing_after_resume", stage_outcome="execution_blocked"
            )
        approval = refreshed

    snapshot = await services.budget.snapshot()
    if snapshot.deadline_exceeded:
        return failure_update("deadline_exceeded:approval", stage_outcome="deadline_exceeded")
    if approval.status == "approved":
        if approval.expires_at <= snapshot.db_now:
            return await _reject_approval(
                services, step, prepared, "approval expired before execution", "approval_expired"
            )
        return {
            "approval_request": {
                "approval_id": str(approval.id),
                "tool_call_id": str(prepared.tool_call_id),
                "status": approval.status,
                "expires_at": approval.expires_at.isoformat(),
            },
            "next_action": "tool_dispatch",
            "failure_reason": None,
            "stage_outcome": None,
        }

    return await _reject_approval(
        services,
        step,
        prepared,
        f"approval {approval.status}",
        "approval_rejected" if approval.status == "rejected" else "approval_expired",
    )


async def _reject_approval(
    services: GraphServices,
    step: StepSnapshot,
    prepared: Any,
    reason: str,
    error_type: str,
) -> dict[str, Any]:
    try:
        await services.tool_execution.reject_prepared(
            prepared,
            context=services.tool_context(
                step_logical_id=step.logical_id,
                step_id=step.id,
                plan_version=int(step.plan_version),
            ),
            fence=services.identity.fence,
            reason=reason,
            error_type=error_type,
        )
    except (LeaseConflictError, NotFoundError) as exc:
        raise LeaseLostError(f"execution lost while rejecting approval: {exc}") from exc
    except (InvalidStateError, DeadlineExceededError):
        pass
    try:
        await services.plan_store.mark_step_failed(services.identity, step.id, error_message=reason)
    except (InvalidStateError, NotFoundError):
        pass
    return failure_update(
        f"{error_type}:{reason}",
        stage_outcome="execution_blocked",
        next_action="finalize",
    )


__all__ = ["approval_gate_node"]
