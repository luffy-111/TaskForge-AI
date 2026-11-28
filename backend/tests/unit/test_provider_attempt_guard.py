"""Provider HTTP attempt guard: every real send reserves persistent budget (03-C).

All HTTP is FakeTransport; no network, no real Qwen balance.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.agent.errors import LeaseLostError
from app.core.execution_errors import (
    BudgetExceededError,
    BudgetPersistenceError,
    DeadlineExceededError,
)
from app.providers.base import AttemptPermit
from app.providers.fake import (
    FakeProtocolAdapter,
    FakeTransport,
    ResponseSpec,
    fake_payload,
)
from app.providers.qwen import QwenProvider
from app.providers.schemas import ChatMessage, LLMRequest, ModelCapabilities, TokenUsage

API_KEY = "guard-test-key-do-not-log"


class _Guard:
    def __init__(
        self,
        *,
        limit: int = 30,
        raise_before: BaseException | None = None,
        after_error: BaseException | None = None,
        deadline_in: float | None = None,
    ) -> None:
        self.limit = limit
        self.raise_before = raise_before
        self.after_error = after_error
        self.deadline_in = deadline_in
        self.permits: list[AttemptPermit] = []
        self.confirmed: list[AttemptPermit] = []
        self.failed: list[tuple[AttemptPermit, BaseException]] = []

    async def before_attempt(self, timeout_seconds: float) -> AttemptPermit:
        if self.raise_before is not None:
            raise self.raise_before
        reserved = len(self.permits)
        if reserved >= self.limit:
            raise BudgetExceededError(
                f"LLM attempt budget exhausted ({reserved}/{self.limit})", scope="llm"
            )
        permit = AttemptPermit(
            attempt_id=str(uuid.uuid4()),
            attempt_number=reserved + 1,
            timeout_seconds=timeout_seconds,
            deadline_monotonic=(
                None if self.deadline_in is None else time.monotonic() + self.deadline_in
            ),
            purpose="test",
        )
        self.permits.append(permit)
        return permit

    async def after_attempt(
        self,
        permit: AttemptPermit,
        usage: TokenUsage,
        *,
        request_id: str | None = None,
    ) -> None:
        if self.after_error is not None:
            raise self.after_error
        self.confirmed.append(permit)

    async def after_failed_attempt(self, permit: AttemptPermit, error: BaseException) -> None:
        self.failed.append((permit, error))


@asynccontextmanager
async def _provider(
    responses: Sequence[ResponseSpec],
    *,
    max_retries: int = 0,
    sleeps: list[float] | None = None,
    retry_base_delay: float = 0.01,
) -> AsyncIterator[tuple[QwenProvider, FakeTransport]]:
    transport = FakeTransport(responses)
    client = transport.client()
    delays = sleeps if sleeps is not None else []

    async def _record_sleep(delay: float) -> None:
        delays.append(delay)

    provider = QwenProvider(
        adapter=FakeProtocolAdapter(),
        api_key=SecretStr(API_KEY),
        base_url="https://example.invalid/v1",
        chat_path="/chat/completions",
        model="test-model",
        capabilities=ModelCapabilities(tool_calling=True),
        timeout_seconds=5.0,
        max_retries=max_retries,
        max_output_tokens=512,
        retry_base_delay_seconds=retry_base_delay,
        retry_max_delay_seconds=retry_base_delay,
        http_client=client,
        sleep=_record_sleep,
    )
    try:
        yield provider, transport
    finally:
        await provider.aclose()
        await client.aclose()


def _request() -> LLMRequest:
    return LLMRequest(messages=[ChatMessage(role="user", content="hi")])


def _ok() -> dict[str, Any]:
    return fake_payload(content="ok", usage={"input_tokens": 1, "output_tokens": 1})


async def test_guard_reserves_before_first_send_and_each_retry() -> None:
    guard = _Guard()
    async with _provider([httpx.ReadTimeout("timed out"), _ok()], max_retries=1) as (
        provider,
        transport,
    ):
        response = await provider.chat_completion(_request(), attempt_guard=guard)

    assert response.content == "ok"
    assert len(transport.requests) == 2
    assert [permit.attempt_number for permit in guard.permits] == [1, 2]
    assert len(guard.failed) == 1 and guard.failed[0][0].attempt_number == 1
    assert len(guard.confirmed) == 1 and guard.confirmed[0].attempt_number == 2
    assert guard.confirmed[0].purpose == "test"


async def test_guard_budget_error_is_not_retried_and_never_sent() -> None:
    guard = _Guard(limit=0)
    async with _provider([_ok(), _ok()], max_retries=2) as (provider, transport):
        with pytest.raises(BudgetExceededError):
            await provider.chat_completion(_request(), attempt_guard=guard)
    assert transport.requests == []


@pytest.mark.parametrize(
    "error",
    [
        DeadlineExceededError("deadline exceeded"),
        LeaseLostError("lease lost"),
        BudgetPersistenceError("commit result unknown"),
    ],
)
async def test_control_plane_errors_are_not_retried_or_sent(error: BaseException) -> None:
    guard = _Guard(raise_before=error)
    async with _provider([_ok(), _ok()], max_retries=2) as (provider, transport):
        with pytest.raises(type(error)):
            await provider.chat_completion(_request(), attempt_guard=guard)
    assert transport.requests == []


async def test_thirty_attempts_allowed_and_thirty_first_is_never_sent() -> None:
    guard = _Guard(limit=30)
    async with _provider([_ok() for _ in range(30)]) as (provider, transport):
        for expected in range(1, 31):
            response = await provider.chat_completion(_request(), attempt_guard=guard)
            assert response.content == "ok"
            assert guard.permits[-1].attempt_number == expected
        assert len(transport.requests) == 30
        with pytest.raises(BudgetExceededError):
            await provider.chat_completion(_request(), attempt_guard=guard)

    assert len(transport.requests) == 30
    assert len(guard.permits) == 30


async def test_confirmation_persistence_failure_is_not_retried() -> None:
    guard = _Guard(after_error=BudgetPersistenceError("confirm commit failed"))
    async with _provider([_ok(), _ok()], max_retries=2) as (provider, transport):
        with pytest.raises(BudgetPersistenceError):
            await provider.chat_completion(_request(), attempt_guard=guard)
    assert len(transport.requests) == 1
    assert len(guard.permits) == 1


async def test_retry_wait_is_capped_by_permit_deadline() -> None:
    sleeps: list[float] = []
    guard = _Guard(deadline_in=0.01)
    async with _provider(
        [httpx.ReadTimeout("timed out"), _ok()],
        max_retries=1,
        sleeps=sleeps,
        retry_base_delay=10.0,
    ) as (provider, _transport):
        await provider.chat_completion(_request(), attempt_guard=guard)

    assert sleeps == [pytest.approx(0.01, abs=0.02)]
