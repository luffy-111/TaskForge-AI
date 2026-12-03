"""Shared helpers for 04-D-3-P acceptance tests (no network, no real Qwen)."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from pydantic import SecretStr
from scripts.acceptance_04d3 import ESTIMATED_AUTHORIZED
from scripts.acceptance_04d3 import make_policy as make_policy
from scripts.acceptance_04d3.context import ExecutionIdentity, current_identity
from scripts.acceptance_04d3.diagnostics import ProviderDiagnostics
from scripts.acceptance_04d3.ledger import APPROVED_PARENT_BATCH_ID, AcceptanceLedger
from scripts.acceptance_04d3.provider import AcceptanceBudgetedProvider
from scripts.acceptance_04d3.transport import AuditedTransport

from app.providers.base import AttemptPermit
from app.providers.openai_compatible import OpenAICompatibleProtocolAdapter
from app.providers.qwen import QwenProvider
from app.providers.schemas import (
    ChatMessage,
    LLMRequest,
    ModelCapabilities,
    TokenUsage,
    ToolDefinition,
)

API_KEY = "synthetic-acceptance-key-do-not-log"
MODEL = "qwen3.7-plus"
BASE_URL = "https://maas.qianwenaiapi.com/compatible-mode/v1"
CHAT_PATH = "/chat/completions"
URL = BASE_URL + CHAT_PATH


class FakeInnerGuard:
    def __init__(self, *, limit: int = 30, fail_before: BaseException | None = None) -> None:
        self.limit = limit
        self.fail_before = fail_before
        self.permits: list[AttemptPermit] = []
        self.confirmed: list[AttemptPermit] = []
        self.failed: list[tuple[AttemptPermit, BaseException]] = []

    async def before_attempt(self, timeout_seconds: float) -> AttemptPermit:
        if self.fail_before is not None:
            raise self.fail_before
        if len(self.permits) >= self.limit:
            from app.core.execution_errors import BudgetExceededError

            raise BudgetExceededError("inner guard limit", scope="llm")
        permit = AttemptPermit(
            attempt_id=str(uuid.uuid4()),
            attempt_number=len(self.permits) + 1,
            timeout_seconds=timeout_seconds,
            deadline_monotonic=time.monotonic() + 60,
            purpose="test",
        )
        self.permits.append(permit)
        return permit

    async def after_attempt(
        self, permit: AttemptPermit, usage: TokenUsage, *, request_id: str | None = None
    ) -> None:
        self.confirmed.append(permit)

    async def after_failed_attempt(self, permit: AttemptPermit, error: BaseException) -> None:
        self.failed.append((permit, error))


def request_payload() -> LLMRequest:
    return LLMRequest(
        messages=[
            ChatMessage(role="system", content="system prompt"),
            ChatMessage(role="user", content="calculate 1+1"),
        ],
        tools=[
            ToolDefinition(
                name="calculator",
                description="calculate",
                parameters={"type": "object", "properties": {"expression": {"type": "string"}}},
            )
        ],
        temperature=0.0,
        max_output_tokens=512,
    )


def success_payload(
    *,
    content: str = '{"status":"target_achieved"}',
    usage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "id": "chatcmpl-test",
        "model": MODEL,
        "choices": [
            {
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": usage
        if usage is not None
        else {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
    }


def make_client(
    handler: Callable[[httpx.Request], httpx.Response],
    ledger: AcceptanceLedger,
    *,
    diagnostics: ProviderDiagnostics | None = None,
):
    audited = AuditedTransport(httpx.MockTransport(handler), ledger=ledger, diagnostics=diagnostics)
    return httpx.AsyncClient(transport=audited, trust_env=False, follow_redirects=False), audited


def make_wrapped_provider(
    ledger: AcceptanceLedger,
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    max_retries: int = 0,
    model: str = MODEL,
    max_output_tokens: int = 512,
    diagnostics: ProviderDiagnostics | None = None,
) -> tuple[AcceptanceBudgetedProvider, AuditedTransport, httpx.AsyncClient]:
    client, audited = make_client(handler, ledger, diagnostics=diagnostics)
    inner = QwenProvider(
        adapter=OpenAICompatibleProtocolAdapter(),
        api_key=SecretStr(API_KEY),
        base_url=BASE_URL,
        chat_path=CHAT_PATH,
        model=model,
        capabilities=ModelCapabilities(tool_calling=True, max_output_tokens=max_output_tokens),
        timeout_seconds=5.0,
        max_retries=max_retries,
        max_output_tokens=max_output_tokens,
        retry_base_delay_seconds=0.0,
        retry_max_delay_seconds=0.0,
        http_client=client,
        sleep=_no_sleep,
    )
    provider = AcceptanceBudgetedProvider(
        inner,
        ledger=ledger,
        allowed_model=MODEL,
        allowed_url=URL,
        allowed_path=CHAT_PATH,
        diagnostics=diagnostics,
    )
    return provider, audited, client


async def _no_sleep(_seconds: float) -> None:
    return None


@asynccontextmanager
async def bound_identity(
    batch_id: str, task_id: str = "task-1", run_id: str = "run-1"
) -> AsyncIterator[ExecutionIdentity]:
    token = current_identity.set(ExecutionIdentity(batch_id, task_id, run_id))
    try:
        yield current_identity.get()  # type: ignore[misc]
    finally:
        current_identity.reset(token)


def build_audited_parent(path: Path) -> Path:
    """Create the synthetic audited 12-attempt parent used by hardening tests."""
    ledger = AcceptanceLedger.initialize(
        path,
        make_policy(
            batch_id=APPROVED_PARENT_BATCH_ID,
            token_policy=ESTIMATED_AUTHORIZED,
            authorized=True,
        ),
    )

    def reserve(task_id: str, input_reserve: int, output_reserve: int):
        return ledger.reserve(
            task_id=task_id,
            run_id=f"run-{uuid.uuid4()}",
            purpose="provider_http_attempt",
            request_fingerprint="f" * 64,
            input_reserve=input_reserve,
            output_reserve=output_reserve,
        )

    def failed(task_id: str) -> None:
        reservation = reserve(task_id, 1556, 512)
        ledger.mark_sent(reservation.attempt_id)
        ledger.record_response(reservation.attempt_id, 401)
        ledger.fail(reservation.attempt_id, error_class="AuthenticationError")

    def confirmed(task_id: str, input_reserve: int, usage: tuple[int, int, int]) -> None:
        reservation = reserve(task_id, input_reserve, 512)
        ledger.mark_sent(reservation.attempt_id)
        ledger.record_response(reservation.attempt_id, 200)
        ledger.confirm(
            reservation.attempt_id,
            prompt_tokens=usage[0],
            completion_tokens=usage[1],
            total_tokens=usage[2],
            usage_reported=True,
        )

    try:
        failed("run01-q1")
        failed("run02-q1")
        confirmed("run03-q1", 1556, (621, 313, 934))
        confirmed("run03-q1", 2680, (1458, 352, 1810))
        confirmed("run03-q2", 1642, (643, 491, 1134))
        confirmed("run03-q2", 3473, (2161, 366, 2527))
        confirmed("run03-q3", 1617, (631, 501, 1132))
        confirmed("run03-q3", 3669, (2312, 415, 2727))
        confirmed("run04-q1", 1556, (621, 299, 920))
        confirmed("run04-q1", 2596, (1460, 293, 1753))
        confirmed("run05-q2", 1642, (643, 512, 1155))
        uncertain = reserve("run06-q2", 1643, 4096)
        ledger.mark_sent(uncertain.attempt_id)
        ledger.fail(
            uncertain.attempt_id,
            error_class="ReadTimeout",
            uncertain_reason="transport_error",
        )
        ledger.stop("provider_terminal_failure:retry_budget_exhausted")
    finally:
        ledger.close()
    return path


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload), encoding="utf-8")
