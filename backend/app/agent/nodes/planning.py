"""planning 节点：一次结构化规划完成目标理解、拆解与 DAG 生成（D09）。"""

from __future__ import annotations

from typing import Any

from app.agent.errors import PlannerError
from app.agent.nodes.common import failure_update, provider_usage_update, step_state
from app.agent.nodes.context import GraphServices
from app.agent.planner import PlannerResult
from app.core.execution_errors import BudgetExceededError, DeadlineExceededError
from app.providers.schemas import TokenUsage as ProviderTokenUsage


async def planning_node(services: GraphServices, state: Any) -> dict[str, Any]:
    services.raise_if_shutdown()
    await services.plan_store.check_active(services.identity)

    # 计划已持久化但 checkpoint 尚未写入时，直接复用业务库事实，避免重复 LLM 调用
    # 和重复步骤。此路径即使 LLM 预算已耗尽也可以恢复执行/验证。
    persisted = await services.plan_store.load_latest_plan(services.identity)
    if persisted is not None:
        version, plan, steps = persisted
        return {
            "plan": plan.model_dump(mode="json"),
            "pending_steps": [step_state(step) for step in steps],
            "plan_version": version,
            "plan_origin": "planner",
            "validation_errors": [],
            "failure_reason": None,
            "stage_outcome": None,
            "next_action": "plan_validation",
        }

    try:
        await services.budget.assert_available("planning")
    except DeadlineExceededError:
        return failure_update(
            "deadline_exceeded:planning",
            stage_outcome="deadline_exceeded",
        )
    except BudgetExceededError as exc:
        return failure_update(
            f"budget_exceeded:{exc.scope}:planning",
            stage_outcome="budget_exhausted",
        )

    # When the business database has no plan, it is authoritative: the first
    # persisted plan must be version 1. A stale checkpoint version must not
    # create an unpersistable version jump after partial data loss.
    plan_version = 1
    llm_call_count = int(state.get("llm_call_count", 0)) + 1
    try:
        result = await services.planner.plan(
            objective=str(state.get("objective", "")),
            requirements=[item for item in state.get("requirements", []) if isinstance(item, str)],
            registry=services.registry,
            max_steps=services.limits.max_steps,
            attempt_guard=services.budget.view("planner"),
        )
    except DeadlineExceededError:
        return {
            "llm_call_count": llm_call_count,
            "failure_reason": "deadline_exceeded:planning",
            "stage_outcome": "deadline_exceeded",
            "next_action": "finalize",
        }
    except BudgetExceededError as exc:
        return {
            "llm_call_count": llm_call_count,
            "failure_reason": f"budget_exceeded:{exc.scope}:planning",
            "stage_outcome": "budget_exhausted",
            "next_action": "finalize",
        }
    except PlannerError as exc:
        usage = exc.usage if isinstance(exc.usage, ProviderTokenUsage) else None
        message = str(exc)
        stage = (
            "invalid_plan"
            if message.startswith(
                ("invalid_plan", "plan_response", "plan_not_object", "empty_plan")
            )
            else "execution_blocked"
        )
        return {
            "llm_call_count": llm_call_count,
            "token_usage": provider_usage_update(usage),
            "failure_reason": f"planning_failed:{message}",
            "stage_outcome": stage,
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
        "plan_origin": "planner",
        "validation_errors": [],
        "failure_reason": None,
        "stage_outcome": None,
        "llm_call_count": llm_call_count,
        "token_usage": provider_usage_update(result.usage),
        "next_action": "plan_validation",
    }
