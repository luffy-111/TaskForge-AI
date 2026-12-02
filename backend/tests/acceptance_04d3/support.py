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
from scripts.acceptance_04d3 import make_policy as make_policy
from scripts.acceptance_04d3.context import ExecutionIdentity, current_identity
from scripts.acceptance_04d3.diagnostics import ProviderDiagnostics
from scripts.acceptance_04d3.ledger import AcceptanceLedger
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


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload), encoding="utf-8")
