"""Restricted semantic Verifier: strict JSON, real evidence IDs, bounded calls."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import pytest

from app.agent.semantic_verifier import (
    SEMANTIC_VERIFIER_MARKER,
    SemanticVerificationError,
    SemanticVerifier,
)
from app.agent.verification import (
    DeterministicResult,
    EvidenceCatalog,
    EvidenceRef,
    SemanticOutput,
    StepEvidence,
    ToolCallEvidence,
    ToolResultEvidence,
    VerificationFacts,
    report_from_semantic,
)
from app.providers.base import BaseProvider
from app.providers.exceptions import ProviderUnavailableError
from app.providers.fake import FakeProvider
from app.providers.schemas import (
    LLMRequest,
    LLMResponse,
    ModelCapabilities,
    TokenUsage,
    ToolCall,
)


def _facts(
    *,
    with_tool: bool = True,
    result_outcome: str = "succeeded",
    historical: bool = False,
) -> tuple[VerificationFacts, uuid.UUID, uuid.UUID]:
    step_id = uuid.uuid4()
    call_id = uuid.uuid4()
    result_id = uuid.uuid4()
    step = StepEvidence(
        id=step_id,
        plan_version=1,
        logical_id="calc",
        name="计算",
        description="计算 1+1",
        status="completed",
        tool_name="calculator" if with_tool else None,
        completion_criteria=("得到数值结果",),
        depends_on=(),
        depends_on_logical=(),
        output_data={"result": 2} if with_tool else {"answer": "ok"},
        error_message=None,
    )
    calls = (
        (
            ToolCallEvidence(
                id=call_id,
                step_id=step_id,
                logical_call_id="calc-1",
                tool_name="calculator",
                status="completed",
            ),
        )
        if with_tool
        else ()
    )
    results = (
        (
            ToolResultEvidence(
                id=result_id,
                tool_call_id=call_id,
                attempt_number=1,
                outcome=result_outcome,
                data={"result": 2},
                error_type=None,
                error_message=None,
            ),
        )
        if with_tool
        else ()
    )
    facts = VerificationFacts(
        plan_version=1,
        objective="计算 1+1",
        acceptance_criteria=("返回计算结果",),
        steps=() if historical else (step,),
        historical_completed_steps=(step,) if historical else (),
        calls=calls,
        results=results,
    )
    return facts, step_id, result_id


def _response(payload: dict[str, Any] | str) -> LLMResponse:
    content = payload if isinstance(payload, str) else json.dumps(payload)
    return LLMResponse(
        model="fake-model",
        content=content,
        finish_reason="stop",
        usage=TokenUsage(input_tokens=2, output_tokens=1, total_tokens=3),
    )


def _pass_payload(step_id: uuid.UUID, result_id: uuid.UUID | None = None) -> dict[str, Any]:
    evidence = [{"kind": "step", "id": str(step_id)}]
    if result_id is not None:
        evidence.append({"kind": "tool_result", "id": str(result_id)})
    return {
        "status": "target_achieved",
        "summary": "目标已达成",
        "unmet_criteria": [],
        "failure_reason": None,
        "evidence": evidence,
        "replannable": False,
        "answer_basis": ["工具结果与目标一致"],
    }


async def test_target_achieved_requires_current_step_and_tool_evidence() -> None:
    facts, step_id, result_id = _facts()
    catalog = EvidenceCatalog(facts)
    provider = FakeProvider([_response(_pass_payload(step_id, result_id))])
    result = await SemanticVerifier(provider).verify(facts=facts, catalog=catalog)

    assert result.output.status == "target_achieved"
    assert result.output.evidence[0] == EvidenceRef(kind="step", id=str(step_id))
    request = provider.requests[0]
    assert SEMANTIC_VERIFIER_MARKER in (request.messages[0].content or "")
    assert request.tools == []
    user = request.messages[1].content or ""
    assert json.loads(user[user.index("{") :])["objective"] == "计算 1+1"


@pytest.mark.parametrize(
    ("evidence", "message"),
    [
        ([{"kind": "step", "id": str(uuid.uuid4())}], "invalid_evidence"),
        ([{"kind": "tool_result", "id": str(uuid.uuid4())}], "invalid_evidence"),
    ],
)
async def test_fabricated_or_other_run_evidence_is_rejected(
    evidence: list[dict[str, str]], message: str
) -> None:
    facts, _step_id, _result_id = _facts()
    payload = _pass_payload(uuid.uuid4())
    payload["evidence"] = evidence
    with pytest.raises(SemanticVerificationError, match=message):
        await SemanticVerifier(FakeProvider([_response(payload)])).verify(
            facts=facts, catalog=EvidenceCatalog(facts)
        )


async def test_target_achieved_without_tool_result_is_rejected() -> None:
    facts, step_id, _result_id = _facts()
    with pytest.raises(SemanticVerificationError, match="tool_evidence_missing"):
        await SemanticVerifier(FakeProvider([_response(_pass_payload(step_id))])).verify(
            facts=facts, catalog=EvidenceCatalog(facts)
        )


async def test_historical_step_alone_cannot_prove_current_plan() -> None:
    facts, step_id, _result_id = _facts(historical=True)
    with pytest.raises(SemanticVerificationError, match="evidence_not_current_plan"):
        await SemanticVerifier(FakeProvider([_response(_pass_payload(step_id))])).verify(
            facts=facts, catalog=EvidenceCatalog(facts)
        )


async def test_failed_tool_result_cannot_be_cited_as_success() -> None:
    facts, step_id, result_id = _facts(result_outcome="failed")
    with pytest.raises(SemanticVerificationError, match="invalid_evidence"):
        await SemanticVerifier(FakeProvider([_response(_pass_payload(step_id, result_id))])).verify(
            facts=facts, catalog=EvidenceCatalog(facts)
        )


async def test_target_achieved_with_empty_evidence_is_rejected() -> None:
    facts, _step_id, _result_id = _facts(with_tool=False)
    payload = _pass_payload(uuid.uuid4())
    payload["evidence"] = []
    with pytest.raises(SemanticVerificationError, match="evidence_missing"):
        await SemanticVerifier(FakeProvider([_response(payload)])).verify(
            facts=facts, catalog=EvidenceCatalog(facts)
        )


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("not json", "invalid_verifier_json"),
        ("[]", "verifier_not_object"),
        (json.dumps({"status": "target_achieved"}), "invalid_verifier_schema"),
        (
            json.dumps(
                {
                    "status": "target_achieved",
                    "summary": "ok",
                    "evidence": [{"kind": "step", "id": str(uuid.uuid4())}],
                    "budget": 100,
                }
            ),
            "invalid_verifier_schema",
        ),
        ("   ", "empty_verifier_response"),
    ],
)
async def test_untrusted_output_is_strictly_rejected(content: str, message: str) -> None:
    facts, _step_id, _result_id = _facts()
    with pytest.raises(SemanticVerificationError, match=message):
        await SemanticVerifier(FakeProvider([_response(content)])).verify(
            facts=facts, catalog=EvidenceCatalog(facts)
        )


async def test_target_not_achieved_can_carry_no_evidence() -> None:
    facts, _step_id, _result_id = _facts()
    payload = {
        "status": "target_not_achieved",
        "summary": "未达成",
        "unmet_criteria": ["缺少结果"],
        "failure_reason": "result_missing",
        "evidence": [],
        "replannable": True,
        "answer_basis": [],
    }
    result = await SemanticVerifier(FakeProvider([_response(payload)])).verify(
        facts=facts, catalog=EvidenceCatalog(facts)
    )
    assert result.output.status == "target_not_achieved"
    assert result.output.replannable is True


async def test_native_tool_calls_are_rejected() -> None:
    facts, _step_id, _result_id = _facts()
    response = LLMResponse(
        model="fake-model",
        content=None,
        tool_calls=[ToolCall(id="call-1", name="calculator", arguments={})],
        finish_reason="tool_calls",
        usage=TokenUsage.unreported(),
    )
    with pytest.raises(SemanticVerificationError, match="unexpected_tool_calls"):
        await SemanticVerifier(FakeProvider([response])).verify(
            facts=facts, catalog=EvidenceCatalog(facts)
        )


async def test_provider_error_is_mapped_without_reverification() -> None:
    facts, _step_id, _result_id = _facts()
    provider = FakeProvider([ProviderUnavailableError("upstream down")])
    with pytest.raises(SemanticVerificationError, match="provider_error:provider_unavailable"):
        await SemanticVerifier(provider).verify(facts=facts, catalog=EvidenceCatalog(facts))
    assert len(provider.requests) == 1


class _SlowProvider(BaseProvider):
    @property
    def model(self) -> str:
        return "slow"

    @property
    def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(tool_calling=False)

    async def chat_completion(
        self, request: LLMRequest, *, attempt_guard: object = None
    ) -> LLMResponse:
        await asyncio.sleep(10)
        raise AssertionError("unreachable")

    async def aclose(self) -> None:
        return None


async def test_semantic_timeout_is_bounded() -> None:
    facts, _step_id, _result_id = _facts()
    with pytest.raises(SemanticVerificationError, match="semantic_timeout"):
        await SemanticVerifier(_SlowProvider(), timeout_seconds=0.01).verify(
            facts=facts, catalog=EvidenceCatalog(facts)
        )


def test_verifier_requires_positive_timeout() -> None:
    with pytest.raises(ValueError):
        SemanticVerifier(FakeProvider([]), timeout_seconds=0)


@pytest.mark.parametrize(
    "overrides",
    [
        {"unmet_criteria": ["仍然缺少结果"]},
        {"failure_reason": "计算失败"},
    ],
)
async def test_target_achieved_with_admitted_unmet_or_failure_is_rejected(
    overrides: dict[str, Any],
) -> None:
    facts, step_id, result_id = _facts()
    payload = {**_pass_payload(step_id, result_id), **overrides}
    with pytest.raises(SemanticVerificationError, match="contradictory_verifier_output"):
        await SemanticVerifier(FakeProvider([_response(payload)])).verify(
            facts=facts, catalog=EvidenceCatalog(facts)
        )


async def test_semantic_failure_can_replan_even_when_deterministic_data_passed() -> None:
    facts, _step_id, _result_id = _facts()
    deterministic = DeterministicResult(
        facts=facts,
        catalog=EvidenceCatalog(facts),
        checks=(),
        data_passed=True,
        status="passed",
        summary="确定性检查通过",
        failure_reason=None,
        replannable=False,
    )
    output = SemanticOutput(
        status="target_not_achieved",
        summary="目标未达成",
        unmet_criteria=["结果不满足目标"],
        failure_reason="semantic_mismatch",
        evidence=[],
        replannable=True,
        answer_basis=[],
    )
    report = report_from_semantic(deterministic, output, evidence=[])
    assert report.passed is False
    assert report.replannable is True
