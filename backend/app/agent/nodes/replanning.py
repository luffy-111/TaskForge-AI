"""Replanning node (03-C): bounded by the persistent replan budget and validator."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from app.agent.nodes.common import failure_update, provider_usage_update
from app.agent.nodes.context import GraphServices
from app.agent.plan import PlanValidationError
from app.agent.replanner import ReplannerError
from app.agent.stage import StageOutcome
from app.agent.verification import VerificationReport
from app.core.execution_errors import (
    BudgetExceededError,
    DeadlineExceededError,
    ReplanExhaustedError,
)


async def replanning_node(services: GraphServices, state: Any) -> dict[str, Any]:
    services.raise_if_shutdown()
    await services.plan_store.check_active(services.identity)

    report = _verification_report(state)
    if report is None or report.passed:
        return failure_update(
            "replan_without_valid_verification_report",
            stage_outcome="execution_blocked",
        )

    # 旧 Checkpoint 可能落后于业务库。若已存在更新版本，先回到 planning
    # 重新读取最新计划，不得基于陈旧报告消耗重规划额度。
    latest_version = await services.plan_store.latest_plan_version(services.identity)
    state_version = int(state.get("plan_version") or 0)
    if latest_version < 1:
        return failure_update("replan_plan_missing", stage_outcome="invalid_plan")
    if state_version != latest_version:
        return {
            "plan_version": latest_version,
            "plan_origin": None,
            "verification_result": None,
            "failure_reason": None,
            "stage_outcome": None,
            "next_action": "planning",
        }

    snapshot = await services.budget.snapshot()
    if snapshot.deadline_exceeded:
        return failure_update("deadline_exceeded:replanning", stage_outcome="deadline_exceeded")
    if not snapshot.replan_available:
        if snapshot.replan_count >= snapshot.max_replans:
            return failure_update("replan_exhausted", stage_outcome="replan_exhausted")
        return failure_update("budget_exceeded:replanning", stage_outcome="budget_exhausted")

    try:
        replan_number = await services.budget.reserve_replan()
    except ReplanExhaustedError:
        return failure_update("replan_exhausted", stage_outcome="replan_exhausted")
    except DeadlineExceededError:
        return failure_update("deadline_exceeded:replanning", stage_outcome="deadline_exceeded")
    except BudgetExceededError as exc:
        return failure_update(
            f"budget_exceeded:{exc.scope}:replanning",
            stage_outcome="budget_exhausted",
        )

    latest = await services.plan_store.load_latest_plan(services.identity)
    if latest is None:
        return failure_update("replan_plan_missing", stage_outcome="invalid_plan")
    version, current_plan, _steps = latest
    if version != latest_version:
        return failure_update("replan_plan_version_changed", stage_outcome="execution_blocked")

    deterministic = await services.deterministic_verifier.verify(services.identity)
    facts = deterministic.facts
    acceptance = list(facts.acceptance_criteria) or list(state.get("acceptance_criteria", []))
    remaining_llm = max(0, services.limits.max_llm_calls - snapshot.llm_attempts_reserved)
    remaining_time = max(0.0, (snapshot.deadline_at - snapshot.db_now).total_seconds())

    try:
        result = await services.replanner.replan(
            objective=facts.objective or str(state.get("objective", "")),
            acceptance_criteria=acceptance,
            current_plan=current_plan,
            facts=facts,
            report=report,
            registry=services.registry,
            max_steps=services.limits.max_steps,
            remaining_llm_calls=remaining_llm,
            remaining_time_seconds=remaining_time,
            attempt_guard=services.budget.view("replanner"),
        )
    except DeadlineExceededError:
        return failure_update("deadline_exceeded:replanner", stage_outcome="deadline_exceeded")
    except BudgetExceededError as exc:
        return failure_update(
            f"budget_exceeded:{exc.scope}:replanner",
            stage_outcome="budget_exhausted",
        )
    except ReplannerError as exc:
        usage = exc.usage
        stage: StageOutcome = (
            "invalid_plan"
            if str(exc).startswith(
                ("invalid_replan", "replan_response", "replan_not_object", "empty_replan")
            )
            else "execution_blocked"
        )
        update = failure_update(
            f"replanning_failed:{exc}",
            stage_outcome=stage,
        )
        if usage is not None:
            update["token_usage"] = provider_usage_update(usage)
        return update

    try:
        services.validator.validate(result.plan)
    except PlanValidationError as exc:
        return failure_update(f"invalid_replan_plan:{exc}", stage_outcome="invalid_plan")

    new_version = version + 1
    return {
        "plan": result.plan.model_dump(mode="json"),
        "pending_steps": [],
        "plan_version": new_version,
        "plan_origin": "replanner",
        "replan_count": replan_number,
        "verification_result": None,
        "failure_reason": None,
        "stage_outcome": None,
        "token_usage": provider_usage_update(result.usage),
        "next_action": "plan_validation",
    }


def _verification_report(state: Any) -> VerificationReport | None:
    raw = state.get("verification_result") if isinstance(state, dict) else None
    if not isinstance(raw, dict):
        return None
    try:
        return VerificationReport.model_validate(raw)
    except ValidationError:
        return None


__all__ = ["replanning_node"]
