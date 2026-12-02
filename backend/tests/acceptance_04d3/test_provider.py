"""T06, T08, T09, T12, T16, T17: Provider wrapper and guard composition."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from scripts.acceptance_04d3.diagnostics import ProviderDiagnostics
from scripts.acceptance_04d3.ledger import AcceptanceLedger
from scripts.acceptance_04d3.policy import AcceptanceBudgetRejected, AcceptanceUsageError
from tests.acceptance_04d3.support import (
    API_KEY,
    FakeInnerGuard,
    bound_identity,
    make_policy,
    make_wrapped_provider,
    request_payload,
    success_payload,
)

from app.core.execution_errors import BudgetExceededError
from app.providers.exceptions import InvalidRequestError, ProviderError


def _ledger(tmp_path: Path, **policy: Any) -> AcceptanceLedger:
    return AcceptanceLedger.initialize(tmp_path / "ledger.sqlite", make_policy(**policy))


@pytest.mark.asyncio
async def test_t06_provider_internal_retries_are_counted_per_http(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls < 3:
            return httpx.Response(429, json={"error": {"message": "slow down"}})
        return httpx.Response(200, json=success_payload())

    provider, audited, client = make_wrapped_provider(ledger, handler, max_retries=2)
    guard = FakeInnerGuard()
    try:
        async with bound_identity(ledger.policy.batch_id):
            response = await provider.chat_completion(request_payload(), attempt_guard=guard)
        assert response.content is not None
        metrics = ledger.metrics()
        assert calls == 3
        assert audited.transport_attempts == 3
        assert metrics.reserved_attempts == 3
        assert metrics.transport_started_attempts == 3
        assert metrics.usage_confirmed_attempts == 1
        assert len(guard.permits) == 3
        assert len(guard.failed) == 2
    finally:
        await client.aclose()
        ledger.close()


@pytest.mark.asyncio
async def test_t08_missing_usage_stops_later_calls(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        payload = success_payload()
        payload.pop("usage")
        return httpx.Response(200, json=payload)

    provider, audited, client = make_wrapped_provider(ledger, handler)
    try:
        async with bound_identity(ledger.policy.batch_id):
            await provider.chat_completion(request_payload(), attempt_guard=FakeInnerGuard())
            with pytest.raises(BudgetExceededError, match="stopped"):
                await provider.chat_completion(request_payload(), attempt_guard=FakeInnerGuard())
        assert calls == 1
        assert audited.transport_attempts == 1
        assert ledger.metrics().batch_status == "stopped"
        assert ledger.metrics().unresolved_attempts >= 1
    finally:
        await client.aclose()
        ledger.close()


@pytest.mark.asyncio
async def test_t09_timeout_is_not_refunded_and_stops(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)

    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("read timed out")

    provider, audited, client = make_wrapped_provider(ledger, handler, max_retries=0)
    try:
        async with bound_identity(ledger.policy.batch_id):
            with pytest.raises(ProviderError):
                await provider.chat_completion(request_payload(), attempt_guard=FakeInnerGuard())
        metrics = ledger.metrics()
        assert audited.transport_attempts == 1
        assert metrics.batch_status == "stopped"
        assert metrics.uncertain_attempts == 1
        assert metrics.batch_remaining_tokens <= 60_000 - 1
        with pytest.raises(AcceptanceBudgetRejected, match="stopped"):
            ledger.reserve(
                task_id="task-1",
                run_id="run-1",
                purpose="planner",
                request_fingerprint="f" * 64,
                input_reserve=1,
                output_reserve=0,
            )
    finally:
        await client.aclose()
        ledger.close()


@pytest.mark.asyncio
async def test_t12_actual_usage_over_reservation_stops(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, task_token_limit=20_000, batch_token_limit=60_000)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=success_payload(
                usage={"prompt_tokens": 5000, "completion_tokens": 5000, "total_tokens": 10000}
            ),
        )

    provider, audited, client = make_wrapped_provider(ledger, handler)
    try:
        async with bound_identity(ledger.policy.batch_id):
            with pytest.raises(AcceptanceUsageError, match="exceeds"):
                await provider.chat_completion(request_payload(), attempt_guard=FakeInnerGuard())
        assert audited.transport_attempts == 1
        assert ledger.metrics().batch_status == "stopped"
    finally:
        await client.aclose()
        ledger.close()


@pytest.mark.asyncio
async def test_t16_task_budget_rejection_sends_no_http(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    reservation = ledger.reserve(
        task_id="task-1",
        run_id="run-1",
        purpose="planner",
        request_fingerprint="f" * 64,
        input_reserve=10,
        output_reserve=10,
    )
    ledger.mark_not_sent(reservation.attempt_id, "setup")
    # Consume the remaining five task attempts with non-blocking reservations.
    for _ in range(5):
        item = ledger.reserve(
            task_id="task-1",
            run_id="run-1",
            purpose="planner",
            request_fingerprint="f" * 64,
            input_reserve=10,
            output_reserve=10,
        )
        ledger.mark_not_sent(item.attempt_id, "setup")

    def handler(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("HTTP must not be sent after budget rejection")

    provider, audited, client = make_wrapped_provider(ledger, handler)
    try:
        async with bound_identity(ledger.policy.batch_id):
            with pytest.raises(BudgetExceededError):
                await provider.chat_completion(request_payload(), attempt_guard=FakeInnerGuard())
        assert audited.transport_attempts == 0
        assert ledger.metrics().reserved_attempts == 6
    finally:
        await client.aclose()
        ledger.close()


@pytest.mark.asyncio
async def test_t17_provider_error_does_not_expose_api_key(tmp_path: Path, caplog) -> None:
    ledger = _ledger(tmp_path)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"error": {"message": f"bad request with {API_KEY}"}},
        )

    provider, _audited, client = make_wrapped_provider(ledger, handler)
    try:
        async with bound_identity(ledger.policy.batch_id):
            with caplog.at_level("DEBUG"):
                with pytest.raises(InvalidRequestError) as exc_info:
                    await provider.chat_completion(
                        request_payload(), attempt_guard=FakeInnerGuard()
                    )
        assert API_KEY not in str(exc_info.value)
        assert API_KEY not in caplog.text
    finally:
        await client.aclose()
        ledger.close()


@pytest.mark.asyncio
async def test_request_model_outside_allowlist_is_rejected_before_http(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    provider, audited, client = make_wrapped_provider(
        ledger, lambda _request: httpx.Response(200, json=success_payload())
    )
    request = request_payload().model_copy(update={"model": "other-model"})
    try:
        async with bound_identity(ledger.policy.batch_id):
            with pytest.raises(BudgetExceededError, match="model"):
                await provider.chat_completion(request, attempt_guard=FakeInnerGuard())
        assert audited.transport_attempts == 0
    finally:
        await client.aclose()
        ledger.close()


@pytest.mark.asyncio
async def test_real_4096_output_reserve_settles_against_reported_usage(tmp_path: Path) -> None:
    """The acceptance output reservation must equal the real max_output_tokens."""
    ledger = _ledger(tmp_path)
    diagnostics = ProviderDiagnostics()
    provider, audited, client = make_wrapped_provider(
        ledger,
        lambda _request: httpx.Response(200, json=success_payload()),
        max_output_tokens=4096,
        diagnostics=diagnostics,
    )
    try:
        async with bound_identity(ledger.policy.batch_id):
            await provider.chat_completion(request_payload(), attempt_guard=FakeInnerGuard())
        rows = ledger._conn.execute(
            "SELECT input_reserve, output_reserve, total_reserve, usage_status FROM attempts"
        ).fetchall()
        assert len(rows) == 1
        row = rows[0]
        assert row["output_reserve"] == 4096
        assert row["total_reserve"] == row["input_reserve"] + 4096
        assert row["usage_status"] == "reported"
        metrics = ledger.metrics()
        assert metrics.transport_started_attempts == 1
        assert metrics.usage_confirmed_attempts == 1
        # Settlement uses the reported usage, never the conservative reserve.
        assert metrics.batch_remaining_tokens == 60_000 - 18
        records = diagnostics.as_list()
        assert len(records) == 1
        assert records[0]["max_output_tokens"] == 4096
        assert records[0]["request_max_output_tokens"] == 512
        assert records[0]["finish_reason"] == "stop"
        assert audited.transport_attempts == 1
    finally:
        await client.aclose()
        ledger.close()


@pytest.mark.asyncio
async def test_4096_output_reserve_fails_closed_when_task_budget_is_insufficient(
    tmp_path: Path,
) -> None:
    """A 4096 output reservation must be refused before any HTTP send."""

    def handler(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("HTTP must not be sent after a budget rejection")

    ledger = _ledger(tmp_path, task_token_limit=4_000)
    provider, audited, client = make_wrapped_provider(ledger, handler, max_output_tokens=4096)
    try:
        async with bound_identity(ledger.policy.batch_id):
            with pytest.raises(AcceptanceBudgetRejected, match="task token"):
                await provider.chat_completion(request_payload(), attempt_guard=FakeInnerGuard())
        assert audited.transport_attempts == 0
        metrics = ledger.metrics()
        assert metrics.reserved_attempts == 0
        assert metrics.blocked_attempts == 1
        assert metrics.batch_status == "open"
    finally:
        await client.aclose()
        ledger.close()
