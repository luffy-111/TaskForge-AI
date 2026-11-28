"""Semantic verification node (03-C): cached conclusion or one bounded LLM call."""

from __future__ import annotations

import logging
from typing import Any

from app.agent.errors import LeaseLostError
from app.agent.nodes.common import provider_usage_update
from app.agent.nodes.context import GraphServices
from app.agent.nodes.verification import report_update
from app.agent.semantic_verifier import SemanticVerificationError
from app.agent.verification import (
    DeterministicResult,
    VerificationReport,
    VerificationStatus,
    blocked_report,
    report_from_deterministic,
    report_from_semantic,
    verification_fingerprint,
)
from app.core.execution_errors import BudgetExceededError, DeadlineExceededError

logger = logging.getLogger(__name__)


async def semantic_verification_node(services: GraphServices, state: Any) -> dict[str, Any]:
    services.raise_if_shutdown()
    await services.plan_store.check_active(services.identity)

    deterministic = await services.deterministic_verifier.verify(services.identity)
    if not deterministic.data_passed:
        snapshot = await services.budget.snapshot()
        return report_update(report_from_deterministic(deterministic), snapshot)

    cached = await services.verification_store.load(
        services.identity,
        plan_version=deterministic.facts.plan_version,
        fingerprint=verification_fingerprint(deterministic.facts),
    )
    if cached is not None and _cached_report_valid(cached, deterministic):
        snapshot = await services.budget.snapshot()
        return report_update(cached, snapshot)

    snapshot = await services.budget.snapshot()
    if not snapshot.semantic_available:
        status: VerificationStatus = (
            "deadline_exhausted" if snapshot.deadline_exceeded else "budget_exhausted"
        )
        reason = (
            "deadline_exceeded:semantic_verification"
            if snapshot.deadline_exceeded
            else "budget_exhausted:semantic_verification"
        )
        report = blocked_report(deterministic, status, reason)
        return report_update(report, snapshot)

    usage_update: dict[str, Any] | None = None
    try:
        semantic = await services.semantic_verifier.verify(
            facts=deterministic.facts,
            catalog=deterministic.catalog,
            attempt_guard=services.budget.view("verifier"),
        )
    except DeadlineExceededError:
        report = blocked_report(
            deterministic, "deadline_exhausted", "deadline_exceeded:semantic_verification"
        )
    except BudgetExceededError as exc:
        report = blocked_report(
            deterministic,
            "budget_exhausted",
            f"budget_exceeded:{exc.scope}:semantic_verification",
        )
    except SemanticVerificationError as exc:
        if exc.usage is not None:
            usage_update = provider_usage_update(exc.usage)
        # 非法/虚构证据、非法 JSON、Provider 错误都按受控阻断处理，不得
        # 通过再次调用 Verifier 或重规划来“修复”验证器的不可信输出。
        report = blocked_report(deterministic, "blocked", f"semantic_verification_failed:{exc}")
    except LeaseLostError:
        raise
    else:
        report = report_from_semantic(
            deterministic,
            semantic.output,
            evidence=list(semantic.output.evidence),
        )
        usage_update = provider_usage_update(semantic.usage)
        try:
            await services.verification_store.save(
                services.identity,
                plan_version=deterministic.facts.plan_version,
                report=report,
                fingerprint=verification_fingerprint(deterministic.facts),
            )
        except LeaseLostError:
            # Losing the lease is a control-plane termination, not a mere cache
            # write failure. Do not continue as if the report were safely saved.
            raise
        except Exception:  # noqa: BLE001 - 缓存写入失败不改变已验证结论
            logger.exception(
                "verification_report_persist_failed",
                extra={"extra_fields": {"run_id": str(services.identity.run_id)}},
            )

    snapshot = await services.budget.snapshot()
    update = report_update(report, snapshot)
    if usage_update is not None:
        update["token_usage"] = usage_update
    return update


def _cached_report_valid(report: VerificationReport, deterministic: DeterministicResult) -> bool:
    if report.passed:
        # Only a report produced by the semantic verifier may be reused as a
        # success. A deterministic-only "passed" shape is not sufficient.
        if not report.semantic_checked:
            return False
        issues = deterministic.catalog.validate(report.evidence, require_success=True)
        if issues:
            return False
        current_ids = {str(step.id) for step in deterministic.facts.steps}
        if not any(ref.kind == "step" and ref.id in current_ids for ref in report.evidence):
            return False
        if any(step.tool_name is not None for step in deterministic.facts.steps) and not any(
            ref.kind == "tool_result" for ref in report.evidence
        ):
            return False
        return True
    return not deterministic.catalog.validate(report.evidence, require_success=False)


__all__ = ["semantic_verification_node", "_cached_report_valid"]
