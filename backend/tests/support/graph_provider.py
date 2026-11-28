"""Graph test helper: auto-pass semantic verification with real evidence IDs.

Only the verifier prompt is intercepted. Planning/replanning prompts are
delegated to the wrapped Provider so existing scripted tests keep their behavior.
The helper still reserves/confirms a real persistent LLM attempt through the
Graph-provided ``AttemptGuard``; it does not create a free verification call.
"""

from __future__ import annotations

import json
from typing import Any

from app.agent.semantic_verifier import SEMANTIC_VERIFIER_MARKER
from app.providers.base import AttemptGuard, BaseProvider
from app.providers.schemas import (
    LLMRequest,
    LLMResponse,
    ModelCapabilities,
    TokenUsage,
)

AUTO_VERIFIER_USAGE = TokenUsage(
    input_tokens=1, output_tokens=1, total_tokens=2, usage_reported=True
)


class VerificationAwareProvider(BaseProvider):
    def __init__(self, inner: BaseProvider) -> None:
        self._inner = inner

    @property
    def model(self) -> str:
        return self._inner.model

    @property
    def capabilities(self) -> ModelCapabilities:
        return self._inner.capabilities

    async def chat_completion(
        self,
        request: LLMRequest,
        *,
        attempt_guard: AttemptGuard | None = None,
    ) -> LLMResponse:
        if not _is_semantic_verifier(request):
            return await self._inner.chat_completion(request, attempt_guard=attempt_guard)
        permit = await attempt_guard.before_attempt(60.0) if attempt_guard is not None else None
        usage = AUTO_VERIFIER_USAGE
        response = LLMResponse(
            model="auto-verifier",
            request_id="auto-verifier",
            content=json.dumps(_pass_payload(request)),
            finish_reason="stop",
            usage=usage,
        )
        if attempt_guard is not None and permit is not None:
            await attempt_guard.after_attempt(permit, usage, request_id=response.request_id)
        return response

    async def aclose(self) -> None:
        await self._inner.aclose()


def _is_semantic_verifier(request: LLMRequest) -> bool:
    return any(
        message.content and SEMANTIC_VERIFIER_MARKER in message.content
        for message in request.messages
    )


def _pass_payload(request: LLMRequest) -> dict[str, Any]:
    user = next(
        (message.content for message in reversed(request.messages) if message.role == "user"),
        None,
    )
    if user is None or "{" not in user:
        raise AssertionError("auto verifier did not receive a JSON prompt")
    payload = json.loads(user[user.index("{") :])
    data = payload["evidence_catalog_data"]
    current = data["current_steps"]
    if not current:
        raise AssertionError("auto verifier has no current steps to cite")
    evidence: list[dict[str, str]] = [{"kind": "step", "id": current[0]["id"]}]
    if any(step.get("tool_name") for step in current):
        succeeded = [
            result
            for result in data.get("tool_results", [])
            if result.get("outcome") == "succeeded"
        ]
        if not succeeded:
            raise AssertionError("auto verifier has no successful tool result to cite")
        evidence.append({"kind": "tool_result", "id": succeeded[0]["id"]})
    return {
        "status": "target_achieved",
        "summary": "自动测试验证通过：当前计划步骤与持久化工具证据一致。",
        "unmet_criteria": [],
        "failure_reason": None,
        "evidence": evidence,
        "replannable": False,
        "answer_basis": ["所有当前计划步骤已完成，并引用了真实证据。"],
    }
