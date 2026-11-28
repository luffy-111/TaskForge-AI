"""Deterministic verification node (03-C)."""

from __future__ import annotations

from typing import Any

from app.agent.budget import BudgetSnapshot
from app.agent.nodes.context import GraphServices
from app.agent.verification import (
    DeterministicResult,
    VerificationReport,
    report_from_deterministic,
)


async def verification_node(services: GraphServices, state: Any) -> dict[str, Any]:
    services.raise_if_shutdown()
    await services.plan_store.check_active(services.identity)

    result = await services.deterministic_verifier.verify(services.identity)
    if not result.data_passed:
        report = report_from_deterministic(result)
        snapshot = await services.budget.snapshot()
        return report_update(report, snapshot)

    # 确定性数据检查通过；语义验证/缓存判断由 semantic_verification 节点完成。
    return {
        "verification_result": None,
        "failure_reason": None,
        "stage_outcome": None,
        "next_action": "semantic",
    }


def report_update(
    report: VerificationReport,
    snapshot: BudgetSnapshot,
) -> dict[str, Any]:
    if report.passed:
        return {
            "verification_result": report.model_dump(mode="json"),
            "failure_reason": None,
            "stage_outcome": None,
            "next_action": "finalize",
        }
    if report.replannable and snapshot.replan_available:
        return {
            "verification_result": report.model_dump(mode="json"),
            "failure_reason": report.failure_reason or report.summary,
            "stage_outcome": None,
            "next_action": "replan",
        }
    final = report
    if report.replannable:
        final = report.model_copy(update={"replannable": False})
    return {
        "verification_result": final.model_dump(mode="json"),
        "failure_reason": final.failure_reason or final.summary,
        "stage_outcome": failure_stage_outcome(final, snapshot),
        "next_action": "finalize",
    }


def failure_stage_outcome(report: VerificationReport, snapshot: BudgetSnapshot) -> str:
    if report.status == "deadline_exhausted" or snapshot.deadline_exceeded:
        return "deadline_exceeded"
    if report.status == "budget_exhausted":
        return "budget_exhausted"
    if (
        report.status in ("target_not_achieved", "insufficient_evidence")
        and snapshot.replan_count >= snapshot.max_replans
    ):
        return "replan_exhausted"
    if report.status in ("target_not_achieved", "insufficient_evidence"):
        if snapshot.llm_exhausted or snapshot.token_exhausted:
            return "budget_exhausted"
        return "verification_failed"
    if report.status == "incomplete":
        return "incomplete"
    if report.status in ("blocked", "inconsistent_data"):
        return "execution_blocked"
    return "execution_blocked"


def deterministic_failure_update(
    result: DeterministicResult, snapshot: BudgetSnapshot
) -> dict[str, Any]:
    return report_update(report_from_deterministic(result), snapshot)


__all__ = [
    "verification_node",
    "report_update",
    "failure_stage_outcome",
    "deterministic_failure_update",
]
