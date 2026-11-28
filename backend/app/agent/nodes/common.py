"""节点共享的可序列化 State 更新与摘要工具。"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from app.agent.plan_store import StepSnapshot, ToolOutcomeSnapshot
from app.agent.stage import StageOutcome
from app.agent.state import TokenUsage
from app.providers.schemas import TokenUsage as ProviderTokenUsage
from app.services.tool_execution import ToolExecutionResponse

MAX_STAGE_ANSWER_CHARS = 32_000
MAX_OBSERVATION_CHARS = 2_000
MAX_SUMMARY_VALUE_CHARS = 1_000


def failure_update(
    reason: str,
    *,
    observations: Sequence[str] = (),
    stage_failed: bool = True,
    next_action: str = "finalize",
    stage_outcome: StageOutcome = "failed",
) -> dict[str, Any]:
    update: dict[str, Any] = {
        "failure_reason": reason,
        "next_action": next_action,
    }
    if stage_failed:
        update["stage_outcome"] = stage_outcome
    if observations:
        update["observations"] = [
            bounded_text(item, MAX_OBSERVATION_CHARS) for item in observations
        ]
    return update


def provider_usage_update(usage: ProviderTokenUsage | None) -> dict[str, Any]:
    token_usage = (
        TokenUsage.from_provider(usage) if usage is not None else TokenUsage.unreported_call()
    )
    return token_usage.model_dump(mode="json")


def bounded_text(value: object, limit: int) -> str:
    text = str(value)
    if len(text) <= limit:
        return text
    return text[: limit - 12] + "...[截断]"


def step_state(step: StepSnapshot) -> dict[str, Any]:
    return {
        "id": step.logical_id,
        "step_uuid": str(step.id),
        "name": step.name,
        "status": step.status,
        "tool_name": step.tool_name,
        "step_index": step.step_index,
        "depends_on": list(step.depends_on_logical),
    }


def _bounded_value(value: object) -> object:
    try:
        encoded = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return "[unserializable]"
    if len(encoded) <= MAX_SUMMARY_VALUE_CHARS:
        return value
    return encoded[: MAX_SUMMARY_VALUE_CHARS - 12] + "...[截断]"


def completed_step_entry(step: StepSnapshot) -> dict[str, Any]:
    return {
        "id": step.logical_id,
        "step_uuid": str(step.id),
        "name": step.name,
        "status": step.status,
        "tool_name": step.tool_name,
        "output": _bounded_value(step.output_data),
    }


def tool_summary(response: ToolExecutionResponse) -> dict[str, Any]:
    return {
        "tool_call_id": str(response.tool_call_id),
        "provider_tool_call_id": response.provider_tool_call_id,
        "logical_call_id": response.logical_call_id,
        "tool_name": response.tool_name,
        "outcome": response.outcome,
        "attempt_number": response.attempt_number,
        "reused": response.reused,
        "data": _bounded_value(response.data),
        "error_type": response.error_type,
        "error_message": bounded_text(response.error_message, MAX_OBSERVATION_CHARS)
        if response.error_message
        else None,
        "execution_time_ms": response.execution_time_ms,
    }


def completed_observation(step: StepSnapshot, evidence: ToolOutcomeSnapshot | None) -> str:
    if evidence is None:
        return bounded_text(
            f"step {step.logical_id} 完成（纯推理步骤，无工具调用）", MAX_OBSERVATION_CHARS
        )
    message = (
        f"step {step.logical_id} 完成：tool={evidence.tool_name} "
        f"outcome={evidence.outcome} attempt={evidence.attempt_number}"
    )
    return bounded_text(message, MAX_OBSERVATION_CHARS)


def failed_observation(step: StepSnapshot, reason: str) -> str:
    return bounded_text(f"step {step.logical_id} 失败：{reason}", MAX_OBSERVATION_CHARS)


def unique_completed_update(state: Any, step: StepSnapshot) -> list[dict[str, Any]]:
    completed = state.get("completed_steps", []) if isinstance(state, dict) else []
    if any(isinstance(item, dict) and item.get("id") == step.logical_id for item in completed):
        return []
    return [completed_step_entry(step)]


def unique_observation_update(state: Any, observation: str) -> list[str]:
    existing = state.get("observations", []) if isinstance(state, dict) else []
    if observation in existing:
        return []
    return [observation]


def build_stage_answer(state: Any) -> str:
    if not isinstance(state, dict):
        return ""
    raw_plan = state.get("plan")
    plan: dict[str, Any] = raw_plan if isinstance(raw_plan, dict) else {}
    raw_steps = plan.get("steps")
    steps: list[Any] = raw_steps if isinstance(raw_steps, list) else []
    step_summaries = [
        {
            "id": item.get("id"),
            "tool_name": item.get("tool_name"),
            "name": item.get("name"),
        }
        for item in steps[:50]
        if isinstance(item, dict)
    ]
    raw_tool_results = state.get("tool_results")
    tool_results: list[Any] = raw_tool_results if isinstance(raw_tool_results, list) else []
    tool_summaries = [
        {
            "tool_name": item.get("tool_name"),
            "outcome": item.get("outcome"),
            "attempt_number": item.get("attempt_number"),
            "data": _bounded_value(item.get("data")),
            "error": item.get("error_message"),
        }
        for item in tool_results[:50]
        if isinstance(item, dict)
    ]
    raw_observations = state.get("observations")
    observation_items: list[Any] = raw_observations if isinstance(raw_observations, list) else []
    observations = [
        bounded_text(item, MAX_OBSERVATION_CHARS)
        for item in observation_items[:50]
        if isinstance(item, str)
    ]
    payload = {
        "stage": "03-B-agent-graph",
        "objective": state.get("objective"),
        "acceptance_criteria": plan.get("acceptance_criteria", []),
        "steps": step_summaries,
        "tool_results": tool_summaries,
        "observations": observations,
        "note": "这是阶段性执行结果；正式任务成功语义由后续 Verifier/终态提交批次完成。",
    }
    encoded = json.dumps(payload, ensure_ascii=False, default=str)
    if len(encoded) <= MAX_STAGE_ANSWER_CHARS:
        return encoded
    return encoded[: MAX_STAGE_ANSWER_CHARS - 20] + "...[stage_truncated]"
