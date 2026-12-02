"""04-D-3-TR: timeout configuration, diagnostics and budget boundary tests."""

from __future__ import annotations

import asyncio
import inspect
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from scripts.acceptance_04d3.diagnostics import ProviderDiagnostics
from scripts.acceptance_04d3.evidence import collect_ledger_attempts
from scripts.acceptance_04d3.isolation import (
    REAL_QWEN_MAX_RETRIES,
    REAL_QWEN_TIMEOUT_SECONDS,
    start_isolated_services,
)
from scripts.acceptance_04d3.ledger import AcceptanceLedger
from scripts.acceptance_04d3.local_qwen import LocalQwenServer
from scripts.acceptance_04d3.policy import (
    ESTIMATED_AUTHORIZED,
    REAL_QWEN_MAX_OUTPUT_TOKENS,
    AcceptanceBudgetRejected,
)
from tests.acceptance_04d3.support import (
    API_KEY,
    FakeInnerGuard,
    bound_identity,
    make_policy,
    make_wrapped_provider,
    request_payload,
    success_payload,
)

from app.agent.errors import PlannerError
from app.agent.planner import Planner
from app.core.config import Settings
from app.providers.base import BaseProvider
from app.providers.exceptions import RetryBudgetExhaustedError
from app.providers.schemas import (
    LLMRequest,
    LLMResponse,
    ModelCapabilities,
    TokenUsage,
)
from app.tools.registry import build_default_registry

TIMEOUT_CASES = [
    (httpx.ConnectTimeout, "connect"),
    (httpx.ReadTimeout, "read"),
    (httpx.WriteTimeout, "write"),
    (httpx.PoolTimeout, "pool"),
]


def _ledger(tmp_path: Path, *, batch_id: str = "batch-test-01", **policy: Any) -> AcceptanceLedger:
    return AcceptanceLedger.initialize(
        tmp_path / "ledger.sqlite",
        make_policy(
            batch_id=batch_id,
            token_policy=ESTIMATED_AUTHORIZED,
            authorized=True,
            **policy,
        ),
    )


def _request_4096() -> LLMRequest:
    return request_payload().model_copy(update={"max_output_tokens": 4096})


def _attempt_rows(ledger: AcceptanceLedger) -> list[Any]:
    return list(
        ledger._conn.execute(
            "SELECT attempt_id, status, error_class, uncertain_reason, "
            "input_reserve, output_reserve, total_reserve, http_status "
            "FROM attempts ORDER BY created_at, attempt_id"
        ).fetchall()
    )


# ------------------------------------------------------------------ T01
@pytest.mark.asyncio
@pytest.mark.parametrize(("exc_cls", "phase"), TIMEOUT_CASES)
async def test_t01_mock_transport_timeout_classification(
    tmp_path: Path, exc_cls: type[httpx.TimeoutException], phase: str
) -> None:
    ledger = _ledger(tmp_path)
    diagnostics = ProviderDiagnostics()
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise exc_cls("simulated timeout")

    provider, audited, client = make_wrapped_provider(
        ledger,
        handler,
        max_output_tokens=REAL_QWEN_MAX_OUTPUT_TOKENS,
        diagnostics=diagnostics,
    )
    try:
        async with bound_identity(ledger.policy.batch_id):
            with pytest.raises(RetryBudgetExhaustedError):
                await provider.chat_completion(_request_4096(), attempt_guard=FakeInnerGuard())
        assert calls == 1
        assert audited.transport_attempts == 1
        rows = _attempt_rows(ledger)
        assert len(rows) == 1
        assert rows[0]["status"] == "uncertain"
        assert rows[0]["error_class"] == exc_cls.__name__
        assert rows[0]["uncertain_reason"] == "transport_error"
        assert rows[0]["output_reserve"] == REAL_QWEN_MAX_OUTPUT_TOKENS
        assert rows[0]["total_reserve"] == (rows[0]["input_reserve"] + rows[0]["output_reserve"])
        assert rows[0]["http_status"] is None
        metrics = ledger.metrics()
        assert metrics.uncertain_attempts == 1
        assert metrics.usage_confirmed_attempts == 0

        records = diagnostics.as_list()
        assert len(records) == 1
        record = records[0]
        assert record["attempt_id"] == rows[0]["attempt_id"]
        assert record["transport_error_class"] == exc_cls.__name__
        assert record["provider_error_class"] == "ProviderTimeoutError"
        assert record["timeout_phase"] == phase
        assert record["error_class"] == exc_cls.__name__
        assert record["classification"] == "PROVIDER_TIMEOUT"
        assert record["http_status"] is None
        assert record["usage"] is None
        assert isinstance(record["elapsed_ms"], int | float) and record["elapsed_ms"] >= 0
        datetime.fromisoformat(record["transport_started_at"])
        datetime.fromisoformat(record["transport_finished_at"])
        serialized = json.dumps(records, ensure_ascii=False)
        assert API_KEY not in serialized
        assert "Bearer" not in serialized
        assert "Authorization" not in serialized
    finally:
        await client.aclose()
        ledger.close()


# ------------------------------------------------------------------ T02
class _DelayedLocalQwenServer(LocalQwenServer):
    """Local controlled service that delays its response by a fixed sleep."""

    def __init__(self, *, response_delay_seconds: float = 1.0, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.response_delay_seconds = response_delay_seconds

    def _handler_class(self) -> type:
        base = super()._handler_class()
        owner = self

        class Handler(base):  # type: ignore[misc, valid-type]
            def _send(self, status: int, payload: dict[str, Any]) -> None:
                # The request has already been read and recorded by the base
                # handler; delaying the response triggers the client's read
                # timeout without losing the request count.
                time.sleep(owner.response_delay_seconds)
                try:
                    super()._send(status, payload)
                except (ConnectionError, OSError):
                    # The client has already timed out and closed the socket.
                    return

        return Handler


def _free_port() -> int:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_t02_local_socket_read_timeout(tmp_path: Path) -> None:
    server = _DelayedLocalQwenServer(response_delay_seconds=1.0)
    base_url = server.start()
    ledger_path = tmp_path / "ledger.sqlite"
    ledger = _ledger(tmp_path, batch_id="d3w-timeout-test")
    ledger.close()
    services = None
    run_id = f"timeout-read-{int(time.time() * 1000)}"
    try:
        services = start_isolated_services(
            run_id=run_id,
            batch_id="d3w-timeout-test",
            provider_base_url=base_url + "/chat/completions",
            backend_port=_free_port(),
            web_port=_free_port(),
            ledger_path=ledger_path,
            qwen_max_output_tokens=REAL_QWEN_MAX_OUTPUT_TOKENS,
            qwen_timeout_seconds=0.2,
        )
        from scripts.acceptance_04d3.isolation import run_scenario_plan

        results = asyncio.run(
            run_scenario_plan(
                f"http://127.0.0.1:{services.backend_port}",
                ["Q2", "Q3"],
                with_conversation=False,
                database_url=services.database_url,
            )
        )
        assert services.provider_timeout_seconds == 0.2
        assert services.provider_max_retries == REAL_QWEN_MAX_RETRIES
        assert len(results) == 1
        assert results[0]["scenario_id"] == "Q2"
        assert results[0]["status"] == "failed"
        assert results[0]["final_answer"] is None
        assert results[0]["database"]["steps"] == []
        assert results[0]["database"]["tool_calls"] == []
        assert results[0]["database"]["tool_results"] == []
        assert "provider_error" in results[0]["database"]["task"]["failure_reason"]
        assert server.request_count == 1
        assert all(item["max_tokens"] == REAL_QWEN_MAX_OUTPUT_TOKENS for item in server.requests)

        metrics = services.ledger.metrics()
        assert metrics.reserved_attempts == 1
        assert metrics.transport_started_attempts == 1
        assert metrics.http_responses_received == 0
        assert metrics.uncertain_attempts == 1
        assert metrics.usage_confirmed_attempts == 0
        assert metrics.batch_status == "stopped"

        diagnostics = services.provider_diagnostics.as_list()
        assert len(diagnostics) == 1
        record = diagnostics[0]
        assert record["transport_error_class"] == "ReadTimeout"
        assert record["provider_error_class"] == "ProviderTimeoutError"
        assert record["timeout_phase"] == "read"
        assert record["error_class"] == "ReadTimeout"
        assert record["classification"] == "PROVIDER_TIMEOUT"
        assert record["http_status"] is None
        assert record["usage"] is None
        assert record["elapsed_ms"] is not None and record["elapsed_ms"] >= 200

        attempts = collect_ledger_attempts(ledger_path, diagnostics)
        assert len(attempts) == 1
        attempt = attempts[0]
        assert attempt["status"] == "uncertain"
        assert attempt["error_class"] == "ReadTimeout"
        assert attempt["uncertain_reason"] == "transport_error"
        assert attempt["output_reserve"] == REAL_QWEN_MAX_OUTPUT_TOKENS
        assert attempt["transport_error_class"] == "ReadTimeout"
        assert attempt["provider_error_class"] == "ProviderTimeoutError"
        assert attempt["timeout_phase"] == "read"
        assert attempt["elapsed_ms"] is not None and attempt["elapsed_ms"] >= 200
    finally:
        if services is not None:
            services.stop()
        server.stop()


# ------------------------------------------------------------------ T03
class _SlowProvider(BaseProvider):
    def __init__(self) -> None:
        self.calls = 0

    @property
    def model(self) -> str:
        return "qwen3.7-plus"

    @property
    def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(tool_calling=True, max_output_tokens=4096)

    async def chat_completion(
        self, request: LLMRequest, *, attempt_guard: Any = None
    ) -> LLMResponse:
        self.calls += 1
        await asyncio.sleep(0.5)
        return LLMResponse(
            model=self.model,
            content="{}",
            usage=TokenUsage(input_tokens=1, output_tokens=1, total_tokens=2),
        )

    async def aclose(self) -> None:
        return None


@pytest.mark.asyncio
async def test_t03_planner_timeout_is_not_provider_timeout() -> None:
    provider = _SlowProvider()
    planner = Planner(provider, timeout_seconds=0.02, max_output_tokens=4096)
    with pytest.raises(PlannerError) as exc_info:
        await planner.plan(
            objective="timeout probe",
            requirements=[],
            registry=build_default_registry(),
            max_steps=10,
        )
    assert "planner_timeout" in str(exc_info.value)
    assert provider.calls == 1


# ------------------------------------------------------------------ T04
@pytest.mark.asyncio
async def test_t04_max_retries_zero_sends_one_http(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    diagnostics = ProviderDiagnostics()
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("timeout")

    provider, _audited, client = make_wrapped_provider(
        ledger,
        handler,
        max_retries=0,
        max_output_tokens=REAL_QWEN_MAX_OUTPUT_TOKENS,
        diagnostics=diagnostics,
    )
    try:
        async with bound_identity(ledger.policy.batch_id):
            with pytest.raises(RetryBudgetExhaustedError):
                await provider.chat_completion(_request_4096(), attempt_guard=FakeInnerGuard())
        assert calls == 1
        rows = _attempt_rows(ledger)
        assert len(rows) == 1 and rows[0]["status"] == "uncertain"
        assert rows[0]["output_reserve"] == REAL_QWEN_MAX_OUTPUT_TOKENS
    finally:
        await client.aclose()
        ledger.close()


@pytest.mark.asyncio
async def test_t04_max_retries_one_sends_two_http_with_independent_reserves(
    tmp_path: Path,
) -> None:
    ledger = _ledger(tmp_path)
    diagnostics = ProviderDiagnostics()
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, json={"error": {"message": "slow down"}})

    provider, _audited, client = make_wrapped_provider(
        ledger,
        handler,
        max_retries=1,
        max_output_tokens=REAL_QWEN_MAX_OUTPUT_TOKENS,
        diagnostics=diagnostics,
    )
    try:
        async with bound_identity(ledger.policy.batch_id):
            with pytest.raises(RetryBudgetExhaustedError):
                await provider.chat_completion(_request_4096(), attempt_guard=FakeInnerGuard())
        assert calls == 2
        rows = _attempt_rows(ledger)
        assert len(rows) == 2
        assert [row["status"] for row in rows] == ["failed", "failed"]
        assert all(row["output_reserve"] == REAL_QWEN_MAX_OUTPUT_TOKENS for row in rows)
        assert all(
            row["total_reserve"] == row["input_reserve"] + row["output_reserve"] for row in rows
        )
        metrics = ledger.metrics()
        assert metrics.reserved_attempts == 2
        assert metrics.transport_started_attempts == 2
        assert metrics.http_responses_received == 2
        assert metrics.usage_confirmed_attempts == 0
        assert metrics.uncertain_attempts == 0
        records = diagnostics.as_list()
        assert len(records) == 2
        assert all(item["http_status"] == 429 for item in records)
        assert all(item["provider_error_class"] == "RateLimitError" for item in records)
        assert all(item["classification"] == "PROVIDER_ERROR" for item in records)
    finally:
        await client.aclose()
        ledger.close()


@pytest.mark.asyncio
async def test_t04_timeout_uncertain_blocks_retry_before_second_http(tmp_path: Path) -> None:
    """A timeout is uncertain; the acceptance ledger must refuse the retry."""
    ledger = _ledger(tmp_path)
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("timeout")

    provider, _audited, client = make_wrapped_provider(
        ledger,
        handler,
        max_retries=1,
        max_output_tokens=REAL_QWEN_MAX_OUTPUT_TOKENS,
    )
    try:
        async with bound_identity(ledger.policy.batch_id):
            with pytest.raises(AcceptanceBudgetRejected):
                await provider.chat_completion(_request_4096(), attempt_guard=FakeInnerGuard())
        assert calls == 1
        rows = _attempt_rows(ledger)
        assert len(rows) == 1
        assert rows[0]["status"] == "uncertain"
        assert rows[0]["output_reserve"] == REAL_QWEN_MAX_OUTPUT_TOKENS
        metrics = ledger.metrics()
        assert metrics.reserved_attempts == 1
        assert metrics.uncertain_attempts == 1
        # An uncertain reservation is never refunded.
        assert metrics.batch_remaining_tokens <= 60_000 - int(rows[0]["total_reserve"])
    finally:
        await client.aclose()
        ledger.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "limit_field",
    ["task_attempt_limit", "batch_attempt_limit"],
)
async def test_t04_retry_cannot_bypass_attempt_budget(tmp_path: Path, limit_field: str) -> None:
    ledger = _ledger(tmp_path, **{limit_field: 1})
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("timeout")

    provider, _audited, client = make_wrapped_provider(
        ledger,
        handler,
        max_retries=1,
        max_output_tokens=REAL_QWEN_MAX_OUTPUT_TOKENS,
    )
    try:
        async with bound_identity(ledger.policy.batch_id):
            with pytest.raises(AcceptanceBudgetRejected):
                await provider.chat_completion(_request_4096(), attempt_guard=FakeInnerGuard())
        assert calls == 1
        rows = _attempt_rows(ledger)
        assert len(rows) == 1 and rows[0]["status"] == "uncertain"
        assert ledger.metrics().reserved_attempts == 1
    finally:
        await client.aclose()
        ledger.close()


# ------------------------------------------------------------------ T05
def test_t05_default_timeout_and_retry_constants_match_production() -> None:
    assert REAL_QWEN_TIMEOUT_SECONDS == 60.0
    assert REAL_QWEN_MAX_RETRIES == 0
    assert Settings.model_fields["qwen_timeout_seconds"].default == REAL_QWEN_TIMEOUT_SECONDS
    assert Settings.model_fields["qwen_max_retries"].default == 3
    assert (
        inspect.signature(start_isolated_services).parameters["qwen_timeout_seconds"].default
        == REAL_QWEN_TIMEOUT_SECONDS
    )


@pytest.mark.asyncio
async def test_t05_request_max_tokens_matches_output_reserve(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    diagnostics = ProviderDiagnostics()
    payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content))
        return httpx.Response(200, json=success_payload())

    provider, _audited, client = make_wrapped_provider(
        ledger,
        handler,
        max_output_tokens=REAL_QWEN_MAX_OUTPUT_TOKENS,
        diagnostics=diagnostics,
    )
    try:
        async with bound_identity(ledger.policy.batch_id):
            await provider.chat_completion(_request_4096(), attempt_guard=FakeInnerGuard())
        assert payloads[0]["max_tokens"] == REAL_QWEN_MAX_OUTPUT_TOKENS
        rows = _attempt_rows(ledger)
        assert len(rows) == 1
        assert rows[0]["output_reserve"] == REAL_QWEN_MAX_OUTPUT_TOKENS
        assert rows[0]["status"] == "confirmed"
        record = diagnostics.as_list()[0]
        assert record["max_output_tokens"] == REAL_QWEN_MAX_OUTPUT_TOKENS
        assert record["request_max_output_tokens"] == REAL_QWEN_MAX_OUTPUT_TOKENS
        assert record["elapsed_ms"] is not None
    finally:
        await client.aclose()
        ledger.close()
