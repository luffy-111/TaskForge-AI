"""Provider wrapper that puts every real HTTP attempt through the ledger.

The real ``QwenProvider`` and ``OpenAICompatibleProtocolAdapter`` remain the
only implementations that build and send requests. This wrapper only composes
their existing ``AttemptGuard`` hook; it never replaces the production Provider
with a simplified fake.
"""

from __future__ import annotations

from urllib.parse import urlparse

from scripts.acceptance_04d3.context import current_identity
from scripts.acceptance_04d3.diagnostics import ProviderDiagnostics
from scripts.acceptance_04d3.guard import AcceptanceAttemptGuard
from scripts.acceptance_04d3.ledger import AcceptanceLedger

from app.core.execution_errors import BudgetExceededError
from app.providers.base import AttemptGuard, BaseProvider
from app.providers.schemas import LLMRequest, LLMResponse, ModelCapabilities


class AcceptanceBudgetedProvider(BaseProvider):
    def __init__(
        self,
        inner: BaseProvider,
        *,
        ledger: AcceptanceLedger,
        allowed_model: str,
        allowed_url: str,
        allowed_path: str,
        diagnostics: ProviderDiagnostics | None = None,
    ) -> None:
        parsed = urlparse(allowed_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("allowed_url must be an absolute http(s) URL")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("allowed_url must not embed credentials")
        if not allowed_path.startswith("/"):
            raise ValueError("allowed_path must start with /")
        self._inner = inner
        self._ledger = ledger
        self._allowed_model = allowed_model
        self._allowed_url = allowed_url
        self._allowed_path = allowed_path
        self._diagnostics = diagnostics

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
        if attempt_guard is None:
            raise BudgetExceededError(
                "acceptance requires the existing RunBudgetGuard attempt_guard"
            )
        identity = current_identity.get()
        if identity is None:
            raise BudgetExceededError("acceptance execution identity is not bound")
        model = request.model or self._inner.model
        if model != self._allowed_model:
            raise BudgetExceededError(
                "acceptance model is not authorized: " + model[:100], scope="llm"
            )
        if self._inner.model != self._allowed_model:
            raise BudgetExceededError("acceptance Provider model is not authorized")

        guard = AcceptanceAttemptGuard(
            inner=attempt_guard,
            ledger=self._ledger,
            identity=identity,
            request=request,
            model=self._allowed_model,
            max_output_tokens=self._inner.capabilities.max_output_tokens or 4096,
            allowed_url=self._allowed_url,
            allowed_path=self._allowed_path,
            diagnostics=self._diagnostics,
        )
        try:
            response = await self._inner.chat_completion(request, attempt_guard=guard)
            reservation = guard.last_reservation
            if self._diagnostics is not None and reservation is not None:
                self._diagnostics.record_response(reservation.attempt_id, response)
            return response
        except BaseException as exc:
            # If the failure happened outside after_failed_attempt (cancellation,
            # transport rejection, unexpected error), persist an uncertain row and
            # stop the batch instead of silently abandoning a possibly-billed call.
            guard.abandon(f"provider_call_aborted:{type(exc).__name__}")
            guard.note_terminal_failure(exc)
            raise

    async def aclose(self) -> None:
        await self._inner.aclose()


__all__ = ["AcceptanceBudgetedProvider"]
