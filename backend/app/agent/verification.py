"""Structured verification, deterministic checks and evidence validation (03-C).

The database is the authority. Semantic model output is untrusted and can only
pass verification when the deterministic checks pass and every cited evidence
identifier exists in the Run-scoped evidence catalog with a valid status.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.fencing import lock_run_fenced
from app.agent.plan_store import PlanIdentity
from app.core.exceptions import InvalidStateError
from app.models.execution_step import ExecutionStep
from app.models.task import Task
from app.models.task_event import TaskEvent
from app.models.tool_call import ToolCall as ToolCallModel
from app.models.tool_result import ToolResult as ToolResultModel
from app.repositories.execution_step import ExecutionStepRepository
from app.repositories.task_event import TaskEventRepository

TERMINAL_STEP_STATUSES = ("completed", "failed", "skipped")
UNRESOLVED_CALL_STATUSES = ("pending", "running", "uncertain")
MAX_SUMMARY_CHARS = 2000
MAX_DETAIL_CHARS = 500
MAX_CRITERIA_ITEMS = 20
MAX_EVIDENCE_ITEMS = 50
MAX_CHECKS = 40
MAX_ANSWER_BASIS = 20
MAX_ANSWER_BASIS_CHARS = 1000
MAX_STEP_OUTPUT_BYTES = 4096
MAX_REPORT_BYTES = 64 * 1024
VERIFICATION_EVENT = "verification_completed"

VerificationStatus = Literal[
    "passed",
    "target_not_achieved",
    "insufficient_evidence",
    "blocked",
    "budget_exhausted",
    "deadline_exhausted",
    "inconsistent_data",
    "incomplete",
]
EvidenceKind = Literal["step", "tool_call", "tool_result"]


class EvidenceRef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: EvidenceKind
    id: str = Field(min_length=36, max_length=36)


class VerificationCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    passed: bool
    message: str = Field(min_length=1, max_length=MAX_DETAIL_CHARS)


class VerificationReport(BaseModel):
    """Server-owned verification conclusion stored in State and task_events."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: VerificationStatus
    passed: bool
    summary: str = Field(min_length=1, max_length=MAX_SUMMARY_CHARS)
    unmet_criteria: list[str] = Field(default_factory=list, max_length=MAX_CRITERIA_ITEMS)
    failure_reason: str | None = Field(default=None, max_length=MAX_SUMMARY_CHARS)
    evidence: list[EvidenceRef] = Field(default_factory=list, max_length=MAX_EVIDENCE_ITEMS)
    replannable: bool = False
    answer_basis: list[str] = Field(default_factory=list, max_length=MAX_ANSWER_BASIS)
    checks: list[VerificationCheck] = Field(default_factory=list, max_length=MAX_CHECKS)
    semantic_checked: bool = False

    @field_validator("unmet_criteria")
    @classmethod
    def _bounded_criteria(cls, value: list[str]) -> list[str]:
        for item in value:
            if not item.strip() or len(item) > MAX_DETAIL_CHARS:
                raise ValueError("未满足条件必须为 1-500 字符")
        return value

    @field_validator("answer_basis")
    @classmethod
    def _bounded_basis(cls, value: list[str]) -> list[str]:
        for item in value:
            if not item.strip() or len(item) > MAX_ANSWER_BASIS_CHARS:
                raise ValueError("答案依据必须为 1-1000 字符")
        return value

    @model_validator(mode="after")
    def _consistent_passed(self) -> VerificationReport:
        if self.passed != (self.status == "passed"):
            raise ValueError("passed 必须与 status 一致")
        if self.passed and not self.evidence:
            raise ValueError("验证通过必须引用至少一条真实证据")
        return self


class SemanticOutput(BaseModel):
    """Strict 03-C semantic-verifier JSON contract (model output is untrusted)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["target_achieved", "target_not_achieved", "insufficient_evidence"]
    summary: str = Field(min_length=1, max_length=MAX_SUMMARY_CHARS)
    unmet_criteria: list[str] = Field(default_factory=list, max_length=MAX_CRITERIA_ITEMS)
    failure_reason: str | None = Field(default=None, max_length=MAX_SUMMARY_CHARS)
    evidence: list[EvidenceRef] = Field(default_factory=list, max_length=MAX_EVIDENCE_ITEMS)
    replannable: bool = False
    answer_basis: list[str] = Field(default_factory=list, max_length=MAX_ANSWER_BASIS)

    @field_validator("unmet_criteria")
    @classmethod
    def _bounded_criteria(cls, value: list[str]) -> list[str]:
        for item in value:
            if not item.strip() or len(item) > MAX_DETAIL_CHARS:
                raise ValueError("未满足条件必须为 1-500 字符")
        return value

    @field_validator("answer_basis")
    @classmethod
    def _bounded_basis(cls, value: list[str]) -> list[str]:
        for item in value:
            if not item.strip() or len(item) > MAX_ANSWER_BASIS_CHARS:
                raise ValueError("答案依据必须为 1-1000 字符")
        return value


@dataclass(frozen=True)
class StepEvidence:
    id: uuid.UUID
    plan_version: int
    logical_id: str
    name: str
    description: str
    status: str
    tool_name: str | None
    completion_criteria: tuple[str, ...]
    depends_on: tuple[uuid.UUID, ...]
    depends_on_logical: tuple[str, ...]
    output_data: dict[str, Any] | None
    error_message: str | None


@dataclass(frozen=True)
class ToolCallEvidence:
    id: uuid.UUID
    step_id: uuid.UUID | None
    logical_call_id: str
    tool_name: str
    status: str


@dataclass(frozen=True)
class ToolResultEvidence:
    id: uuid.UUID
    tool_call_id: uuid.UUID
    attempt_number: int
    outcome: str
    data: dict[str, Any] | None
    error_type: str | None
    error_message: str | None


@dataclass(frozen=True)
class VerificationFacts:
    plan_version: int
    objective: str
    acceptance_criteria: tuple[str, ...]
    steps: tuple[StepEvidence, ...]
    historical_completed_steps: tuple[StepEvidence, ...]
    calls: tuple[ToolCallEvidence, ...]
    results: tuple[ToolResultEvidence, ...]


class EvidenceCatalog:
    """Run-scoped allowlist of evidence identifiers presented to the model."""

    def __init__(self, facts: VerificationFacts) -> None:
        self._facts = facts
        self._steps = {step.id: step for step in (*facts.historical_completed_steps, *facts.steps)}
        self._calls = {call.id: call for call in facts.calls}
        self._results = {result.id: result for result in facts.results}

    @property
    def facts(self) -> VerificationFacts:
        return self._facts

    def to_prompt(self) -> dict[str, Any]:
        facts = self._facts
        return {
            "plan_version": facts.plan_version,
            "objective": facts.objective,
            "acceptance_criteria": list(facts.acceptance_criteria),
            "current_steps": [
                {
                    "id": str(step.id),
                    "logical_id": step.logical_id,
                    "name": step.name,
                    "status": step.status,
                    "tool_name": step.tool_name,
                    "completion_criteria": list(step.completion_criteria),
                    "output": _bounded_json(step.output_data),
                    "error": step.error_message,
                }
                for step in facts.steps
            ],
            "historical_completed_steps": [
                {
                    "id": str(step.id),
                    "logical_id": step.logical_id,
                    "name": step.name,
                    "plan_version": step.plan_version,
                    "tool_name": step.tool_name,
                    "output": _bounded_json(step.output_data),
                }
                for step in facts.historical_completed_steps
            ],
            "tool_calls": [
                {
                    "id": str(call.id),
                    "step_id": str(call.step_id) if call.step_id else None,
                    "logical_call_id": call.logical_call_id,
                    "tool_name": call.tool_name,
                    "status": call.status,
                }
                for call in facts.calls
            ],
            "tool_results": [
                {
                    "id": str(result.id),
                    "tool_call_id": str(result.tool_call_id),
                    "attempt_number": result.attempt_number,
                    "outcome": result.outcome,
                    "data": _bounded_json(result.data),
                    "error": result.error_message,
                }
                for result in facts.results
            ],
            "evidence_catalog": {
                "step_ids": [str(step.id) for step in self._steps.values()],
                "tool_call_ids": [str(call.id) for call in self._calls.values()],
                "tool_result_ids": [str(result.id) for result in self._results.values()],
            },
        }

    def validate(self, refs: list[EvidenceRef], *, require_success: bool) -> list[str]:
        issues: list[str] = []
        for ref in refs:
            try:
                ref_id = uuid.UUID(ref.id)
            except ValueError:
                issues.append(f"非法证据 ID: {ref.id[:36]}")
                continue
            if ref.kind == "step":
                step = self._steps.get(ref_id)
                if step is None:
                    issues.append(f"步骤证据不存在或不属于当前 Run: {ref.id}")
                elif require_success and step.status != "completed":
                    issues.append(f"步骤证据未完成: {ref.id}")
            elif ref.kind == "tool_call":
                call = self._calls.get(ref_id)
                if call is None:
                    issues.append(f"工具调用证据不存在或不属于当前 Run: {ref.id}")
                elif require_success and call.status != "completed":
                    issues.append(f"工具调用证据未成功: {ref.id}")
            else:
                result = self._results.get(ref_id)
                if result is None:
                    issues.append(f"工具结果证据不存在或不属于当前 Run: {ref.id}")
                elif require_success and result.outcome != "succeeded":
                    issues.append(f"工具结果证据未成功: {ref.id}")
        return issues


@dataclass(frozen=True)
class DeterministicResult:
    facts: VerificationFacts
    catalog: EvidenceCatalog
    checks: tuple[VerificationCheck, ...]
    data_passed: bool
    status: VerificationStatus
    summary: str
    failure_reason: str | None
    replannable: bool


class DeterministicVerifier:
    """Database-only verification; no LLM call and no trust in Checkpoint State."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def verify(self, identity: PlanIdentity) -> DeterministicResult:
        return self.verify_facts(await self._collect(identity))

    def verify_facts(self, facts: VerificationFacts) -> DeterministicResult:
        checks: list[VerificationCheck] = []

        def add(code: str, passed: bool, message: str) -> None:
            checks.append(
                VerificationCheck(code=code, passed=passed, message=message[:MAX_DETAIL_CHARS])
            )

        steps = facts.steps
        add(
            "plan_steps_exist",
            bool(steps),
            "当前计划版本存在步骤" if steps else "当前计划版本没有步骤",
        )
        all_terminal = bool(steps) and all(step.status in TERMINAL_STEP_STATUSES for step in steps)
        add(
            "all_steps_terminal",
            all_terminal,
            "所有步骤已终态" if all_terminal else "仍有未终态步骤",
        )
        failed_steps = [step for step in steps if step.status in ("failed", "skipped")]
        add(
            "no_failed_or_skipped_steps",
            not failed_steps,
            "无失败/跳过步骤"
            if not failed_steps
            else "存在失败/跳过步骤: " + ", ".join(step.logical_id for step in failed_steps[:10]),
        )

        step_map = {step.id: step for step in steps}
        dependency_errors: list[str] = []
        for step in steps:
            if step.status != "completed":
                continue
            for dependency in step.depends_on:
                target = step_map.get(dependency)
                if target is None:
                    dependency_errors.append(f"{step.logical_id} 缺少依赖 {dependency}")
                elif target.status != "completed":
                    dependency_errors.append(f"{step.logical_id} 的依赖 {target.logical_id} 未完成")
        add(
            "dependencies_satisfied",
            not dependency_errors,
            "所有已完成步骤的依赖均已完成"
            if not dependency_errors
            else "; ".join(dependency_errors[:5]),
        )

        calls_by_step: dict[uuid.UUID, list[ToolCallEvidence]] = {}
        for call in facts.calls:
            if call.step_id is not None:
                calls_by_step.setdefault(call.step_id, []).append(call)
        results_by_call: dict[uuid.UUID, list[ToolResultEvidence]] = {}
        for result in facts.results:
            results_by_call.setdefault(result.tool_call_id, []).append(result)

        unresolved_calls: list[ToolCallEvidence] = []
        evidence_errors: list[str] = []
        output_errors: list[str] = []
        # Unresolved calls are a Run-wide fact: a historical completed step is
        # still evidence, so an unresolved newer attempt must not be ignored.
        for call in facts.calls:
            if call.status in UNRESOLVED_CALL_STATUSES:
                unresolved_calls.append(call)
        for step in steps:
            step_calls = calls_by_step.get(step.id, [])
            if step.status == "completed" and step.tool_name is not None:
                successful = [
                    (call, result)
                    for call in step_calls
                    for result in results_by_call.get(call.id, [])
                    if call.status == "completed" and result.outcome == "succeeded"
                ]
                if not successful:
                    evidence_errors.append(f"步骤 {step.logical_id} 缺少成功的工具证据")
                    continue
                call, result = successful[-1]
                output = step.output_data or {}
                if output.get("tool_call_id") != str(call.id):
                    output_errors.append(f"步骤 {step.logical_id} 输出与工具调用不一致")
                if output.get("outcome") != "succeeded":
                    output_errors.append(f"步骤 {step.logical_id} 输出未标记成功")
                if result.data != output.get("data"):
                    output_errors.append(f"步骤 {step.logical_id} 输出数据与工具结果不一致")
            if step.status == "completed" and step.tool_name is None and step.output_data is None:
                output_errors.append(f"纯推理步骤 {step.logical_id} 缺少输出")
        add(
            "tool_evidence_complete",
            not evidence_errors,
            "所有工具步骤都有成功证据" if not evidence_errors else "; ".join(evidence_errors[:5]),
        )
        add(
            "step_output_matches_evidence",
            not output_errors,
            "步骤输出与工具证据一致" if not output_errors else "; ".join(output_errors[:5]),
        )
        add(
            "no_unresolved_tool_calls",
            not unresolved_calls,
            "无 pending/running/uncertain 工具调用"
            if not unresolved_calls
            else "存在未解决工具调用: " + ", ".join(str(call.id) for call in unresolved_calls[:10]),
        )

        if not steps:
            return _deterministic_failure(
                facts, checks, "inconsistent_data", "当前计划没有可验证步骤", False
            )
        if not all_terminal:
            return _deterministic_failure(
                facts, checks, "incomplete", "仍有未完成步骤，不能验证", False
            )
        if dependency_errors or evidence_errors or output_errors:
            reason = "; ".join((dependency_errors + evidence_errors + output_errors)[:5])
            return _deterministic_failure(
                facts, checks, "inconsistent_data", f"执行数据不一致: {reason}", False
            )
        if unresolved_calls:
            return _deterministic_failure(
                facts,
                checks,
                "blocked",
                "存在未解决的工具调用（uncertain/running/pending），不得声明成功",
                False,
            )
        if failed_steps:
            first = failed_steps[0]
            reason = f"step_failed:{first.logical_id}"
            if first.error_message:
                reason = f"{reason}:{first.error_message[:300]}"
            return _deterministic_failure(facts, checks, "target_not_achieved", reason, True)

        return DeterministicResult(
            facts=facts,
            catalog=EvidenceCatalog(facts),
            checks=tuple(checks),
            data_passed=True,
            status="passed",
            summary="确定性验证通过，等待语义验证",
            failure_reason=None,
            replannable=False,
        )

    async def _collect(self, identity: PlanIdentity) -> VerificationFacts:
        async with self._session_factory() as session:
            await lock_run_fenced(
                session,
                run_id=identity.run_id,
                task_id=identity.task_id,
                user_id=identity.user_id,
                fence=identity.fence,
            )
            facts = await collect_verification_facts(session, identity)
            await session.rollback()
            return facts


async def collect_verification_facts(
    session: AsyncSession,
    identity: PlanIdentity,
) -> VerificationFacts:
    """Read verification facts from the business database using one session.

    The caller owns the transaction and the Run row lock. Finalization and the
    normal verifier therefore evaluate exactly the same server-owned facts.
    """
    task = await session.get(Task, identity.task_id)
    if task is None or task.user_id != identity.user_id:
        raise InvalidStateError("Task not found for verification facts")
    all_steps = await ExecutionStepRepository(session).list_for_run(identity.run_id)
    latest = max((step.plan_version for step in all_steps), default=0)
    current = [step for step in all_steps if step.plan_version == latest]
    historical = [
        step for step in all_steps if step.plan_version < latest and step.status == "completed"
    ]
    acceptance = _acceptance_criteria(current, task)
    evidence_step_ids = [step.id for step in (*current, *historical)]
    calls: list[ToolCallModel] = []
    results: list[ToolResultModel] = []
    if evidence_step_ids:
        calls = list(
            (
                await session.execute(
                    select(ToolCallModel)
                    .where(
                        ToolCallModel.run_id == identity.run_id,
                        ToolCallModel.step_id.in_(evidence_step_ids),
                    )
                    .order_by(
                        ToolCallModel.created_at.asc(),
                        ToolCallModel.id.asc(),
                    )
                )
            )
            .scalars()
            .all()
        )
    if calls:
        results = list(
            (
                await session.execute(
                    select(ToolResultModel)
                    .where(ToolResultModel.tool_call_id.in_([call.id for call in calls]))
                    .order_by(
                        ToolResultModel.created_at.asc(),
                        ToolResultModel.id.asc(),
                    )
                )
            )
            .scalars()
            .all()
        )
    return VerificationFacts(
        plan_version=latest,
        objective=task.objective,
        acceptance_criteria=tuple(acceptance),
        steps=tuple(_step_evidence(step) for step in current),
        historical_completed_steps=tuple(_step_evidence(step) for step in historical),
        calls=tuple(_call_evidence(call) for call in calls),
        results=tuple(_result_evidence(result) for result in results),
    )


def _deterministic_failure(
    facts: VerificationFacts,
    checks: list[VerificationCheck],
    status: VerificationStatus,
    reason: str,
    replannable: bool,
) -> DeterministicResult:
    return DeterministicResult(
        facts=facts,
        catalog=EvidenceCatalog(facts),
        checks=tuple(checks),
        data_passed=False,
        status=status,
        summary=reason[:MAX_SUMMARY_CHARS],
        failure_reason=reason[:MAX_SUMMARY_CHARS],
        replannable=replannable,
    )


def report_from_deterministic(result: DeterministicResult) -> VerificationReport:
    return VerificationReport(
        status=result.status,
        passed=False,
        summary=result.summary,
        unmet_criteria=[],
        failure_reason=result.failure_reason,
        evidence=[],
        replannable=result.replannable,
        answer_basis=[],
        checks=list(result.checks),
        semantic_checked=False,
    )


def report_from_semantic(
    deterministic: DeterministicResult,
    semantic: SemanticOutput,
    *,
    evidence: list[EvidenceRef],
) -> VerificationReport:
    status: VerificationStatus
    passed = False
    if semantic.status == "target_achieved":
        status = "passed"
        passed = True
    elif semantic.status == "target_not_achieved":
        status = "target_not_achieved"
    else:
        status = "insufficient_evidence"
    replannable = (
        not passed
        and deterministic.data_passed
        and semantic.replannable
        and status in ("target_not_achieved", "insufficient_evidence")
    )
    checks = list(deterministic.checks) + [
        VerificationCheck(
            code="semantic_verification",
            passed=passed,
            message=(semantic.summary or "语义验证完成")[:MAX_DETAIL_CHARS],
        )
    ]
    return VerificationReport(
        status=status,
        passed=passed,
        summary=semantic.summary,
        unmet_criteria=list(semantic.unmet_criteria),
        failure_reason=None if passed else (semantic.failure_reason or semantic.summary),
        evidence=evidence,
        replannable=replannable,
        answer_basis=list(semantic.answer_basis),
        checks=checks,
        semantic_checked=True,
    )


def blocked_report(
    deterministic: DeterministicResult,
    status: VerificationStatus,
    reason: str,
) -> VerificationReport:
    checks = list(deterministic.checks) + [
        VerificationCheck(
            code="semantic_verification_blocked",
            passed=False,
            message=reason[:MAX_DETAIL_CHARS],
        )
    ]
    return VerificationReport(
        status=status,
        passed=False,
        summary=reason[:MAX_SUMMARY_CHARS],
        unmet_criteria=[],
        failure_reason=reason[:MAX_SUMMARY_CHARS],
        evidence=[],
        replannable=False,
        answer_basis=[],
        checks=checks,
        semantic_checked=False,
    )


class VerificationStore:
    """Persist the semantic verification conclusion as an auditable Run event.

    The cached report is only a way to avoid a duplicate verifier LLM call when
    the final Checkpoint write fails. It is revalidated against current database
    evidence before reuse and is never trusted as execution authority.
    """

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def save(
        self,
        identity: PlanIdentity,
        *,
        plan_version: int,
        report: VerificationReport,
        fingerprint: str | None = None,
    ) -> None:
        payload = report.model_dump(mode="json")
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > MAX_REPORT_BYTES:
            raise InvalidStateError("verification report exceeds persisted size limit")
        async with self._session_factory() as session:
            await lock_run_fenced(
                session,
                run_id=identity.run_id,
                task_id=identity.task_id,
                user_id=identity.user_id,
                fence=identity.fence,
            )
            await TaskEventRepository(session).append_run_event(
                run_id=identity.run_id,
                event_type=VERIFICATION_EVENT,
                event_source="verifier",
                event_data={
                    "plan_version": plan_version,
                    "status": report.status,
                    "passed": report.passed,
                    "input_fingerprint": fingerprint,
                    "report": payload,
                },
                fence=identity.fence,
            )
            await session.commit()

    async def load(
        self,
        identity: PlanIdentity,
        *,
        plan_version: int,
        fingerprint: str | None = None,
    ) -> VerificationReport | None:
        async with self._session_factory() as session:
            await lock_run_fenced(
                session,
                run_id=identity.run_id,
                task_id=identity.task_id,
                user_id=identity.user_id,
                fence=identity.fence,
            )
            event = (
                await session.execute(
                    select(TaskEvent)
                    .where(
                        TaskEvent.run_id == identity.run_id,
                        TaskEvent.event_type == VERIFICATION_EVENT,
                        TaskEvent.event_data["plan_version"].astext == str(plan_version),
                    )
                    .order_by(TaskEvent.sequence_number.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            data = (
                event.event_data if event is not None and isinstance(event.event_data, dict) else {}
            )
            payload = data.get("report")
            stored_fingerprint = data.get("input_fingerprint")
            await session.rollback()
        if fingerprint is not None and stored_fingerprint != fingerprint:
            # The cached conclusion was produced from different verification
            # inputs (or is a legacy event without a fingerprint). Re-verify.
            return None
        if payload is None:
            return None
        try:
            return VerificationReport.model_validate(payload)
        except Exception:  # noqa: BLE001 - 损坏缓存按不存在处理，重新验证
            return None


def _step_evidence(step: ExecutionStep) -> StepEvidence:
    data = step.input_data if isinstance(step.input_data, dict) else {}
    criteria = data.get("completion_criteria")
    dependency_logical = data.get("depends_on_logical")
    tool_name = data.get("tool_name")
    return StepEvidence(
        id=step.id,
        plan_version=step.plan_version,
        logical_id=step.logical_id,
        name=step.name,
        description=step.description or step.name,
        status=step.status,
        tool_name=tool_name if isinstance(tool_name, str) else None,
        completion_criteria=tuple(
            item
            for item in (criteria if isinstance(criteria, list) else [])
            if isinstance(item, str)
        ),
        depends_on=tuple(step.depends_on or ()),
        depends_on_logical=tuple(
            item
            for item in (dependency_logical if isinstance(dependency_logical, list) else [])
            if isinstance(item, str)
        ),
        output_data=dict(step.output_data) if isinstance(step.output_data, dict) else None,
        error_message=step.error_message,
    )


def _call_evidence(call: ToolCallModel) -> ToolCallEvidence:
    return ToolCallEvidence(
        id=call.id,
        step_id=call.step_id,
        logical_call_id=call.logical_call_id,
        tool_name=call.tool_name,
        status=call.status,
    )


def _result_evidence(result: ToolResultModel) -> ToolResultEvidence:
    return ToolResultEvidence(
        id=result.id,
        tool_call_id=result.tool_call_id,
        attempt_number=result.attempt_number,
        outcome=result.outcome,
        data=dict(result.output_data) if isinstance(result.output_data, dict) else None,
        error_type=result.error_type,
        error_message=result.error_message,
    )


def verification_fingerprint(facts: VerificationFacts) -> str:
    """Stable identity of the exact inputs a verification conclusion was based on.

    The cache may only be reused when the current database facts produce the same
    fingerprint. IDs alone are not enough: plan version, step outputs, tool calls
    and tool results are all part of the input.
    """

    def _step(step: StepEvidence) -> dict[str, Any]:
        return {
            "id": str(step.id),
            "plan_version": step.plan_version,
            "logical_id": step.logical_id,
            "name": step.name,
            "description": step.description,
            "status": step.status,
            "tool_name": step.tool_name,
            "completion_criteria": list(step.completion_criteria),
            "depends_on": sorted(str(item) for item in step.depends_on),
            "depends_on_logical": list(step.depends_on_logical),
            "output_data": step.output_data,
            "error_message": step.error_message,
        }

    payload = {
        "plan_version": facts.plan_version,
        "objective": facts.objective,
        "acceptance_criteria": list(facts.acceptance_criteria),
        "steps": [_step(step) for step in facts.steps],
        "historical_completed_steps": [_step(step) for step in facts.historical_completed_steps],
        "calls": [
            {
                "id": str(call.id),
                "step_id": str(call.step_id) if call.step_id is not None else None,
                "logical_call_id": call.logical_call_id,
                "tool_name": call.tool_name,
                "status": call.status,
            }
            for call in facts.calls
        ],
        "results": [
            {
                "id": str(result.id),
                "tool_call_id": str(result.tool_call_id),
                "attempt_number": result.attempt_number,
                "outcome": result.outcome,
                "data": result.data,
                "error_type": result.error_type,
                "error_message": result.error_message,
            }
            for result in facts.results
        ],
    }
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _acceptance_criteria(steps: list[ExecutionStep], task: Task | None) -> list[str]:
    if steps:
        data = steps[0].input_data if isinstance(steps[0].input_data, dict) else {}
        raw = data.get("acceptance_criteria")
        if isinstance(raw, list):
            values = [item for item in raw if isinstance(item, str) and item.strip()]
            if values:
                return values[:MAX_CRITERIA_ITEMS]
    if task is not None and isinstance(task.acceptance_criteria, list):
        return [
            item for item in task.acceptance_criteria if isinstance(item, str) and item.strip()
        ][:MAX_CRITERIA_ITEMS]
    return []


def _bounded_json(value: object) -> object:
    if value is None:
        return None
    try:
        encoded = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return "[unserializable]"
    if len(encoded.encode("utf-8")) <= MAX_STEP_OUTPUT_BYTES:
        return value
    return {"truncated": True, "original_bytes": len(encoded.encode("utf-8"))}
