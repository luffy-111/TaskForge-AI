"""Acceptance-only Provider diagnostics.

Records bounded, non-sensitive metadata for every real Provider attempt. It
never stores raw model content, request/response bodies, headers, API keys or
environment values. The diagnostics are written into acceptance Evidence so a
future truncation (``finish_reason=length``) can be identified without guessing.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.agent.semantic_verifier import SEMANTIC_VERIFIER_MARKER
from app.providers.schemas import LLMRequest, LLMResponse, TokenUsage


def _stage(request: LLMRequest) -> str:
    for message in request.messages:
        content = message.content or ""
        if SEMANTIC_VERIFIER_MARKER in content:
            return "semantic_verifier"
        if "任务规划器" in content:
            return "planner"
        if "重规划器" in content:
            return "replanner"
    return "unknown"


def _usage(usage: TokenUsage) -> dict[str, Any]:
    return {
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "total_tokens": usage.total_tokens,
        "usage_reported": usage.usage_reported,
    }


_TIMEOUT_PHASES = {
    "ConnectTimeout": "connect",
    "ReadTimeout": "read",
    "WriteTimeout": "write",
    "PoolTimeout": "pool",
}


def timeout_phase_for(error_class: str | None) -> str | None:
    """Map a raw httpx timeout class name to its transport phase."""
    if not error_class:
        return None
    return _TIMEOUT_PHASES.get(error_class)


def _classification(finish_reason: str) -> str | None:
    if finish_reason == "length":
        return "OUTPUT_TRUNCATED_REPORTED"
    if finish_reason == "content_filter":
        return "OUTPUT_FILTERED_REPORTED"
    if finish_reason == "stop":
        return "OUTPUT_STOP_REPORTED"
    return None


@dataclass
class ProviderDiagnostics:
    """Per-attempt response metadata, keyed by acceptance attempt id."""

    _records: dict[str, dict[str, Any]] = field(default_factory=dict)

    def record_attempt(
        self,
        *,
        attempt_id: str,
        task_id: str,
        run_id: str,
        request_fingerprint: str,
        max_output_tokens: int,
        request: LLMRequest,
    ) -> None:
        self._records[attempt_id] = {
            "attempt_id": attempt_id,
            "task_id": task_id,
            "run_id": run_id,
            "request_fingerprint": request_fingerprint,
            "max_output_tokens": max_output_tokens,
            "request_max_output_tokens": request.max_output_tokens,
            "stage": _stage(request),
            "http_status": None,
            "finish_reason": "unknown",
            "content_length": None,
            "content_sha256": None,
            "request_id": None,
            "usage": None,
            "error_class": None,
            "transport_error_class": None,
            "provider_error_class": None,
            "timeout_phase": None,
            "elapsed_ms": None,
            "transport_started_at": None,
            "transport_finished_at": None,
            "classification": None,
            "created_at": datetime.now(UTC).isoformat(),
        }

    def record_http(self, attempt_id: str, status_code: int | None) -> None:
        record = self._records.get(attempt_id)
        if record is not None:
            record["http_status"] = status_code

    def record_response(self, attempt_id: str, response: LLMResponse) -> None:
        record = self._records.get(attempt_id)
        if record is None:
            return
        content = response.content
        finish_reason = response.finish_reason or "unknown"
        record.update(
            {
                "finish_reason": finish_reason,
                "content_length": len(content) if isinstance(content, str) else None,
                "content_sha256": (
                    hashlib.sha256(content.encode("utf-8")).hexdigest()
                    if isinstance(content, str)
                    else None
                ),
                "request_id": response.request_id,
                "usage": _usage(response.usage),
                "classification": _classification(finish_reason),
            }
        )

    def record_transport_started(self, attempt_id: str, started_at: str) -> None:
        record = self._records.get(attempt_id)
        if record is not None:
            record["transport_started_at"] = started_at

    def record_transport_finished(
        self,
        attempt_id: str,
        *,
        finished_at: str,
        elapsed_ms: float,
        error_class: str | None = None,
    ) -> None:
        record = self._records.get(attempt_id)
        if record is None:
            return
        record["transport_finished_at"] = finished_at
        record["elapsed_ms"] = elapsed_ms
        if error_class is None:
            return
        # Preserve the first raw transport exception type; never let the
        # Provider-level normalized error overwrite it.
        if record["transport_error_class"] is None:
            record["transport_error_class"] = error_class
        if record["error_class"] is None:
            record["error_class"] = error_class
        phase = timeout_phase_for(error_class)
        if phase is not None:
            record["timeout_phase"] = phase
            record["classification"] = "PROVIDER_TIMEOUT"
        elif record["classification"] is None:
            record["classification"] = "TRANSPORT_ERROR"

    def record_provider_failure(self, attempt_id: str, error_class: str) -> None:
        """Record the Provider-normalized error without overwriting transport facts."""
        record = self._records.get(attempt_id)
        if record is None:
            return
        record["provider_error_class"] = error_class
        if record["error_class"] is None:
            record["error_class"] = error_class
        if error_class == "ProviderTimeoutError" or record["timeout_phase"] is not None:
            record["classification"] = "PROVIDER_TIMEOUT"
        elif record["classification"] is None:
            record["classification"] = "PROVIDER_ERROR"

    def record_failure(self, attempt_id: str, error_class: str) -> None:
        record = self._records.get(attempt_id)
        if record is not None:
            record["error_class"] = error_class
            record["classification"] = "PROVIDER_ERROR"

    def as_list(self) -> list[dict[str, Any]]:
        return [
            dict(record)
            for record in sorted(
                self._records.values(), key=lambda item: (item["created_at"], item["attempt_id"])
            )
        ]


__all__ = ["ProviderDiagnostics", "timeout_phase_for"]
