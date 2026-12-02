"""Deterministic tests for acceptance Provider diagnostics (no network)."""

from __future__ import annotations

import hashlib
import json

from scripts.acceptance_04d3.diagnostics import ProviderDiagnostics

from app.agent.semantic_verifier import SEMANTIC_VERIFIER_MARKER
from app.providers.schemas import ChatMessage, LLMRequest, LLMResponse, TokenUsage


def _request(system: str = "你是 TaskForge 的任务规划器") -> LLMRequest:
    return LLMRequest(
        messages=[
            ChatMessage(role="system", content=system),
            ChatMessage(role="user", content="calculate"),
        ],
        max_output_tokens=4096,
    )


def _record(
    diagnostics: ProviderDiagnostics,
    *,
    attempt_id: str = "attempt-1",
    finish_reason: str = "length",
    content: str = '{"steps": [',
) -> None:
    diagnostics.record_attempt(
        attempt_id=attempt_id,
        task_id="task-1",
        run_id="run-1",
        request_fingerprint="f" * 64,
        max_output_tokens=4096,
        request=_request(),
    )
    diagnostics.record_http(attempt_id, 200)
    diagnostics.record_response(
        attempt_id,
        LLMResponse(
            model="qwen3.7-plus",
            content=content,
            finish_reason=finish_reason,  # type: ignore[arg-type]
            usage=TokenUsage(input_tokens=10, output_tokens=5, total_tokens=15),
            request_id="req-1",
        ),
    )


def test_diagnostics_associate_attempt_and_detect_truncation() -> None:
    diagnostics = ProviderDiagnostics()
    _record(diagnostics)
    records = diagnostics.as_list()
    assert len(records) == 1
    record = records[0]
    assert record["attempt_id"] == "attempt-1"
    assert record["task_id"] == "task-1"
    assert record["run_id"] == "run-1"
    assert record["stage"] == "planner"
    assert record["max_output_tokens"] == 4096
    assert record["request_max_output_tokens"] == 4096
    assert record["http_status"] == 200
    assert record["finish_reason"] == "length"
    assert record["classification"] == "OUTPUT_TRUNCATED_REPORTED"
    assert record["content_length"] == len('{"steps": [')
    assert record["content_sha256"] == hashlib.sha256(b'{"steps": [').hexdigest()
    assert record["request_id"] == "req-1"
    assert record["usage"] == {
        "input_tokens": 10,
        "output_tokens": 5,
        "total_tokens": 15,
        "usage_reported": True,
    }


def test_diagnostics_never_store_raw_content() -> None:
    diagnostics = ProviderDiagnostics()
    _record(diagnostics, content="SECRET_MODEL_CONTENT")
    serialized = json.dumps(diagnostics.as_list(), ensure_ascii=False)
    assert "SECRET_MODEL_CONTENT" not in serialized
    assert "Authorization" not in serialized
    assert "api_key" not in serialized.lower()


def test_diagnostics_keep_unknown_finish_reason() -> None:
    diagnostics = ProviderDiagnostics()
    diagnostics.record_attempt(
        attempt_id="attempt-unknown",
        task_id="task-1",
        run_id="run-1",
        request_fingerprint="f" * 64,
        max_output_tokens=4096,
        request=_request(),
    )
    diagnostics.record_response(
        "attempt-unknown",
        LLMResponse(model="qwen3.7-plus", content="{}", finish_reason="unknown"),
    )
    record = diagnostics.as_list()[0]
    assert record["finish_reason"] == "unknown"
    assert record["classification"] is None
    assert record["http_status"] is None


def test_diagnostics_classify_semantic_verifier_stage() -> None:
    diagnostics = ProviderDiagnostics()
    diagnostics.record_attempt(
        attempt_id="attempt-verifier",
        task_id="task-1",
        run_id="run-1",
        request_fingerprint="f" * 64,
        max_output_tokens=4096,
        request=_request(f"{SEMANTIC_VERIFIER_MARKER}\nverify"),
    )
    assert diagnostics.as_list()[0]["stage"] == "semantic_verifier"


def test_diagnostics_record_failure_without_guessing_stage() -> None:
    diagnostics = ProviderDiagnostics()
    diagnostics.record_attempt(
        attempt_id="attempt-failure",
        task_id="task-1",
        run_id="run-1",
        request_fingerprint="f" * 64,
        max_output_tokens=4096,
        request=_request(system="ordinary system prompt"),
    )
    diagnostics.record_failure("attempt-failure", "ProviderTimeoutError")
    record = diagnostics.as_list()[0]
    assert record["stage"] == "unknown"
    assert record["error_class"] == "ProviderTimeoutError"
    assert record["classification"] == "PROVIDER_ERROR"
    assert record["finish_reason"] == "unknown"
