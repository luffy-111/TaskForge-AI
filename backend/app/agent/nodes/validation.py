"""plan_validation 节点：服务端 DAG/工具/参数校验后才持久化并允许执行。"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from app.agent.errors import PlanPersistenceConflictError
from app.agent.nodes.common import failure_update, step_state
from app.agent.nodes.context import GraphServices
from app.agent.plan import ExecutionPlan, PlanValidationError


async def plan_validation_node(services: GraphServices, state: Any) -> dict[str, Any]:
    services.raise_if_shutdown()
    await services.plan_store.check_active(services.identity)

    plan_version = max(1, int(state.get("plan_version") or 0))
    origin = state.get("plan_origin")
    plan = _load_plan_from_state(state)
    if plan is None:
        persisted = await services.plan_store.load_latest_plan(services.identity)
        if persisted is None:
            return failure_update("plan_missing", stage_outcome="invalid_plan")
        plan_version, plan, steps = persisted
        return _persisted_success(plan, steps, plan_version)

    # A checkpoint may lag behind a plan version already committed by the
    # business database. Never validate/execute the stale copy: reload the
    # latest persisted plan instead.
    latest_version = await services.plan_store.latest_plan_version(services.identity)
    if latest_version > plan_version:
        return {
            "plan": None,
            "pending_steps": [],
            "plan_version": latest_version,
            "plan_origin": None,
            "validation_errors": [],
            "failure_reason": None,
            "stage_outcome": None,
            "next_action": "planning",
        }

    try:
        services.validator.validate(plan)
    except PlanValidationError as exc:
        if origin == "replanner":
            # Replanner 候选计划非法：不得回到 planning/Replanner 形成无界循环。
            return {
                "validation_errors": exc.as_state(),
                "plan": None,
                "pending_steps": [],
                "failure_reason": f"invalid_replan_plan:{exc}",
                "stage_outcome": "invalid_plan",
                "next_action": "finalize",
            }
        # 已持久化的计划不能被重新规划静默覆盖；只有“尚未持久化的新计划”
        # 才允许在预算内回到 planning 修复。否则持久化同一无效计划会形成
        # 无 LLM 计数的校验循环，且会绕过“版本推进必须来自 Replanner”。
        persisted_version = await services.plan_store.latest_plan_version(services.identity)
        can_retry = (
            persisted_version == 0
            and int(state.get("llm_call_count", 0)) < services.limits.max_llm_calls
            and int(state.get("step_count", 0)) < services.limits.max_steps
        )
        return {
            "validation_errors": exc.as_state(),
            "plan": None,
            "pending_steps": [],
            "failure_reason": str(exc),
            "stage_outcome": None if can_retry else "invalid_plan",
            "next_action": "planning" if can_retry else "finalize",
        }

    try:
        if origin == "replanner":
            steps = await services.plan_store.persist_replan(
                services.identity,
                plan,
                plan_version=plan_version,
                previous_version=plan_version - 1,
            )
        else:
            steps = await services.plan_store.persist_plan(
                services.identity,
                plan,
                plan_version=plan_version,
            )
    except PlanPersistenceConflictError as exc:
        return failure_update(
            f"plan_persist_conflict:{exc}",
            stage_outcome="invalid_plan" if origin == "replanner" else "execution_blocked",
        )

    return {
        "plan": plan.model_dump(mode="json"),
        "pending_steps": [step_state(step) for step in steps],
        "plan_version": plan_version,
        "plan_origin": None,
        "validation_errors": [],
        "failure_reason": None,
        "stage_outcome": None,
        "next_action": "execute",
    }


def _load_plan_from_state(state: Any) -> ExecutionPlan | None:
    raw = state.get("plan") if isinstance(state, dict) else None
    if not isinstance(raw, dict):
        return None
    try:
        return ExecutionPlan.model_validate(raw)
    except ValidationError:
        return None


def _persisted_success(plan: ExecutionPlan, steps: Any, plan_version: int) -> dict[str, Any]:
    return {
        "plan": plan.model_dump(mode="json"),
        "pending_steps": [step_state(step) for step in steps],
        "plan_version": plan_version,
        "plan_origin": None,
        "validation_errors": [],
        "failure_reason": None,
        "stage_outcome": None,
        "next_action": "execute",
    }
