"""finalize 节点：依据通过验证的真实证据生成阶段答案；绝不写 Task/Run 终态（D03）。"""

from __future__ import annotations

import json
from typing import Any

from pydantic import ValidationError

from app.agent.nodes.context import GraphServices
from app.agent.verification import VerificationReport

MAX_FINAL_ANSWER_CHARS = 32_000


async def finalize_node(services: GraphServices, state: Any) -> dict[str, Any]:
    # 停机后不再生成新的阶段结果或写入最后一次 checkpoint。
    services.raise_if_shutdown()
    # 这里不检查租约写入、不更新数据库：最后一次 checkpoint 必须仍能看到
    # Run 处于 running，否则 FencedSaver 会拒绝写入。
    report = _verification_report(state)
    if report is not None and report.passed and report.semantic_checked:
        return {
            "final_answer": build_verified_answer(state, report),
            "stage_outcome": "verified",
            "failure_reason": None,
            "status": "running",
            "next_action": None,
        }

    stage = state.get("stage_outcome")
    if stage in (None, "completed", "verified", "failed"):
        stage = _failure_stage(state, report)
    return {
        "final_answer": None,
        "stage_outcome": stage,
        "failure_reason": state.get("failure_reason"),
        "status": "running",
        "next_action": None,
    }


def _verification_report(state: Any) -> VerificationReport | None:
    raw = state.get("verification_result") if isinstance(state, dict) else None
    if not isinstance(raw, dict):
        return None
    try:
        return VerificationReport.model_validate(raw)
    except ValidationError:
        return None


def _failure_stage(state: Any, report: VerificationReport | None) -> str:
    if report is not None:
        if report.status == "deadline_exhausted":
            return "deadline_exceeded"
        if report.status == "budget_exhausted":
            return "budget_exhausted"
        if report.status == "incomplete":
            return "incomplete"
        if report.status in ("blocked", "inconsistent_data"):
            return "execution_blocked"
        return "verification_failed"
    reason = str(state.get("failure_reason") or "")
    if "deadline" in reason:
        return "deadline_exceeded"
    if "budget_exceeded" in reason:
        return "budget_exhausted"
    if "plan" in reason:
        return "invalid_plan"
    if "replan" in reason:
        return "replan_exhausted"
    return "execution_blocked" if reason else "incomplete"


def build_verified_answer(state: Any, report: VerificationReport) -> str:
    """Deterministic final answer: no extra model call and no fabricated evidence."""
    raw_plan = state.get("plan") if isinstance(state, dict) else None
    plan: dict[str, Any] = raw_plan if isinstance(raw_plan, dict) else {}
    completed = state.get("completed_steps", []) if isinstance(state, dict) else []
    tool_results = state.get("tool_results", []) if isinstance(state, dict) else []
    payload = {
        "stage": "03-c-verified",
        "objective": state.get("objective") if isinstance(state, dict) else None,
        "verification": {
            "status": report.status,
            "summary": report.summary,
            "unmet_criteria": list(report.unmet_criteria),
            "evidence": [{"kind": item.kind, "id": item.id} for item in report.evidence],
            "checks": [
                {"code": check.code, "passed": check.passed, "message": check.message}
                for check in report.checks
            ],
            "answer_basis": list(report.answer_basis),
            "note": (
                "语义验证是受限模型基于持久化证据的判断，不是形式化正确性证明；"
                "正式 Task/Run 终态由后续图外终态提交批次完成。"
            ),
        },
        "acceptance_criteria": plan.get("acceptance_criteria", []),
        "completed_steps": [_bounded(item) for item in completed[:50] if isinstance(item, dict)],
        "tool_results": [_bounded(item) for item in tool_results[:50] if isinstance(item, dict)],
    }
    encoded = json.dumps(payload, ensure_ascii=False, default=str)
    if len(encoded) <= MAX_FINAL_ANSWER_CHARS:
        return encoded
    return encoded[: MAX_FINAL_ANSWER_CHARS - 20] + "...[answer_truncated]"


def _bounded(value: object) -> object:
    try:
        encoded = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return "[unserializable]"
    if len(encoded) <= 2000:
        return value
    return encoded[:1980] + "...[truncated]"


__all__ = ["finalize_node", "build_verified_answer"]
