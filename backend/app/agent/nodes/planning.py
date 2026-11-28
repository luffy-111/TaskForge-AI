"""planning 节点：一次结构化规划完成目标理解、拆解与 DAG 生成（D09）。"""

from __future__ import annotations

from typing import Any

from app.agent.budget import llm_budget_reason
from app.agent.errors import PlannerError
from app.agent.nodes.common import failure_update, provider_usage_update, step_state
from app.agent.nodes.context import GraphServices
from app.agent.planner import PlannerResult
from app.providers.schemas import TokenUsage as ProviderTokenUsage


async def planning_node(services: GraphServices, state: Any) -> dict[str, Any]:
    services.raise_if_shutdown()
    await services.plan_store.check_active(services.identity)

    reason = llm_budget_reason(state, services.limits)
    if reason is not None:
        return failure_update(reason)

    # 计划已持久化但 checkpoint 尚未写入时，直接复用业务库事实，避免重复 LLM 调用
    # 和重复步骤。
    persisted = await services.plan_store.load_latest_plan(services.identity)
    if persisted is not None:
        version, plan, steps = persisted
        return {
            "plan": plan.model_dump(mode="json"),
            "pending_steps": [step_state(step) for step in steps],
            "plan_version": version,
            "validation_errors": [],
            "failure_reason": None,
            "next_action": "plan_validation",
        }

    plan_version = max(1, int(state.get("plan_version") or 0))
    llm_call_count = int(state.get("llm_call_count", 0)) + 1
    try:
        result = await services.planner.plan(
            objective=str(state.get("objective", "")),
            requirements=[item for item in state.get("requirements", []) if isinstance(item, str)],
            registry=services.registry,
            max_steps=services.limits.max_steps,
        )
    except PlannerError as exc:
        usage = exc.usage if isinstance(exc.usage, ProviderTokenUsage) else None
        return {
            "llm_call_count": llm_call_count,
            "token_usage": provider_usage_update(usage),
            "failure_reason": f"planning_failed:{exc}",
            "stage_outcome": "failed",
            "next_action": "finalize",
        }

    return _planning_success(result, plan_version, llm_call_count)


def _planning_success(
    result: PlannerResult, plan_version: int, llm_call_count: int
) -> dict[str, Any]:
    return {
        "plan": result.plan.model_dump(mode="json"),
        "pending_steps": [],
        "plan_version": plan_version,
        "validation_errors": [],
        "failure_reason": None,
        "llm_call_count": llm_call_count,
        "token_usage": provider_usage_update(result.usage),
        "next_action": "plan_validation",
    }
