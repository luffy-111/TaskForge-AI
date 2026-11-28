"""observation 节点：依据真实持久化的工具结果更新步骤与 State 摘要。"""

from __future__ import annotations

from typing import Any

from app.agent.nodes.common import (
    completed_observation,
    failed_observation,
    failure_update,
    unique_completed_update,
    unique_observation_update,
)
from app.agent.nodes.context import GraphServices
from app.agent.nodes.execution import parse_step_uuid
from app.agent.plan_store import StepSnapshot, ToolOutcomeSnapshot


async def observation_node(services: GraphServices, state: Any) -> dict[str, Any]:
    services.raise_if_shutdown()
    await services.plan_store.check_active(services.identity)

    step_id = parse_step_uuid(state.get("current_step_uuid"))
    if step_id is None:
        return failure_update("observation_step_missing")

    step = await services.plan_store.get_step(services.identity, step_id)
    if step.status == "completed":
        return _completed_update(state, step, evidence=None)
    if step.status in ("failed", "skipped"):
        return _already_failed_update(state, step)

    if step.tool_name is None:
        snapshot = await services.plan_store.mark_step_completed(
            services.identity,
            step.id,
            output_data={
                "type": "reasoning",
                "description": step.description[:2000],
            },
        )
        return _completed_update(state, snapshot, evidence=None)

    evidence = await services.plan_store.latest_tool_outcome(services.identity, step.id)
    if evidence is None:
        return await _fail_step(services, state, step, "tool_result_missing")
    if evidence.outcome is None:
        # pending/running 调用不得被描述为成功；03-B 不在 observation 内执行工具。
        return await _fail_step(services, state, step, f"tool_call_not_completed:{evidence.status}")
    if evidence.outcome == "succeeded":
        snapshot = await services.plan_store.mark_step_completed(
            services.identity,
            step.id,
            output_data={
                "tool_call_id": str(evidence.tool_call_id),
                "tool_name": evidence.tool_name,
                "outcome": evidence.outcome,
                "attempt_number": evidence.attempt_number,
                "data": evidence.data,
            },
        )
        return _completed_update(state, snapshot, evidence=evidence)

    reason = evidence.error_type or evidence.outcome
    if evidence.error_message:
        reason = f"{reason}: {evidence.error_message}"
    return await _fail_step(services, state, step, reason, evidence=evidence)


def _completed_update(
    state: Any, step: StepSnapshot, *, evidence: ToolOutcomeSnapshot | None
) -> dict[str, Any]:
    observation = completed_observation(step, evidence)
    return {
        "completed_steps": unique_completed_update(state, step),
        "observations": unique_observation_update(state, observation),
        "current_step_id": None,
        "current_step_uuid": None,
        "current_logical_call_id": None,
        "current_tool_call_id": None,
        "tool_response": None,
        "next_action": "execute",
    }


def _already_failed_update(state: Any, step: StepSnapshot) -> dict[str, Any]:
    reason = step.error_message or f"step {step.logical_id} 未成功"
    observation = failed_observation(step, reason)
    return {
        "failure_reason": f"step_failed:{step.logical_id}:{reason}",
        "observations": unique_observation_update(state, observation),
        "current_step_id": None,
        "current_step_uuid": None,
        "current_logical_call_id": None,
        "current_tool_call_id": None,
        "tool_response": None,
        "next_action": "execute",
    }


async def _fail_step(
    services: GraphServices,
    state: Any,
    step: StepSnapshot,
    reason: str,
    *,
    evidence: ToolOutcomeSnapshot | None = None,
) -> dict[str, Any]:
    output = (
        {
            "tool_call_id": str(evidence.tool_call_id),
            "tool_name": evidence.tool_name,
            "outcome": evidence.outcome,
            "attempt_number": evidence.attempt_number,
            "data": evidence.data,
            "error_type": evidence.error_type,
            "error_message": evidence.error_message,
        }
        if evidence is not None
        else None
    )
    snapshot = await services.plan_store.mark_step_failed(
        services.identity,
        step.id,
        error_message=reason,
        output_data=output,
    )
    observation = failed_observation(snapshot, reason)
    return {
        "failure_reason": f"step_failed:{snapshot.logical_id}:{reason}",
        "observations": unique_observation_update(state, observation),
        "current_step_id": None,
        "current_step_uuid": None,
        "current_logical_call_id": None,
        "current_tool_call_id": None,
        "tool_response": None,
        "next_action": "execute",
    }
