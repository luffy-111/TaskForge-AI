"""AttemptGuard composition for the acceptance ledger.

Every call to ``before_attempt`` is one real Provider HTTP attempt (QwenProvider
invokes the guard before each send, including internal retries). The batch
reservation is committed before the inner RunBudgetGuard is called and before
any HTTP request can leave the process.
"""

from __future__ import annotations

import hashlib
from typing import Any

from scripts.acceptance_04d3.context import (
    AttemptContext,
    ExecutionIdentity,
    current_attempt,
)
from scripts.acceptance_04d3.diagnostics import ProviderDiagnostics
from scripts.acceptance_04d3.estimator import TokenEstimate, estimate_request
from scripts.acceptance_04d3.ledger import AcceptanceLedger, Reservation

from app.core.execution_errors import BudgetExceededError, DeadlineExceededError
from app.providers.base import AttemptGuard, AttemptPermit
from app.providers.exceptions import ProviderError, ProviderTimeoutError
from app.providers.schemas import LLMRequest, TokenUsage


def request_fingerprint(request: LLMRequest) -> str:
    encoded = request.model_dump_json().encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class AcceptanceAttemptGuard:
    """Batch ledger gate around the existing per-Run AttemptGuard."""

    def __init__(
        self,
        *,
        inner: AttemptGuard,
        ledger: AcceptanceLedger,
        identity: ExecutionIdentity,
        request: LLMRequest,
        model: str,
        max_output_tokens: int,
        allowed_url: str,
        allowed_path: str,
        diagnostics: ProviderDiagnostics | None = None,
    ) -> None:
        self._inner = inner
        self._ledger = ledger
        self._identity = identity
        self._request = request
        self._model = model
        self._max_output_tokens = max_output_tokens
        self._allowed_url = allowed_url
        self._allowed_path = allowed_path
        self._diagnostics = diagnostics
        self._fingerprint = request_fingerprint(request)
        self._reservation: Reservation | None = None
        self._last_reservation: Reservation | None = None
        self._permit: AttemptPermit | None = None
        self._estimate: TokenEstimate | None = None
        self._context_token: Any = None

    @property
    def reservation(self) -> Reservation | None:
        return self._reservation

    @property
    def last_reservation(self) -> Reservation | None:
        return self._last_reservation

    async def before_attempt(self, timeout_seconds: float) -> AttemptPermit:
        if self._reservation is not None:
            raise BudgetExceededError("acceptance attempt guard reused before completion")

        estimate = estimate_request(self._request, max_output_tokens=self._max_output_tokens)
        reservation = self._ledger.reserve(
            task_id=self._identity.task_id,
            run_id=self._identity.run_id,
            purpose="provider_http_attempt",
            request_fingerprint=self._fingerprint,
            input_reserve=estimate.input_tokens,
            output_reserve=estimate.output_reserve,
        )
        self._reservation = reservation
        self._last_reservation = reservation
        self._estimate = estimate
        if self._diagnostics is not None:
            self._diagnostics.record_attempt(
                attempt_id=reservation.attempt_id,
                task_id=reservation.task_id,
                run_id=reservation.run_id,
                request_fingerprint=self._fingerprint,
                max_output_tokens=self._max_output_tokens,
                request=self._request,
            )
        try:
            permit = await self._inner.before_attempt(timeout_seconds)
        except BaseException:
            self._ledger.mark_not_sent(reservation.attempt_id, "run_guard_rejected")
            self._reservation = None
            raise
        self._permit = permit

        context = AttemptContext(
            ledger=self._ledger,
            reservation=reservation,
            allowed_model=self._model,
            allowed_url=self._allowed_url,
            allowed_path=self._allowed_path,
        )
        self._context_token = current_attempt.set(context)
        return permit

    async def after_attempt(
        self,
        permit: AttemptPermit,
        usage: TokenUsage,
        *,
        request_id: str | None = None,
    ) -> None:
        reservation = self._require_reservation(permit)
        try:
            result = self._ledger.confirm(
                reservation.attempt_id,
                prompt_tokens=usage.input_tokens,
                completion_tokens=usage.output_tokens,
                total_tokens=usage.total_tokens,
                usage_reported=usage.usage_reported,
            )
            if result.status == "missing":
                # Keep the current response usable, but the batch is stopped:
                # every later before_attempt will fail closed.
                pass
        finally:
            self._clear_context()
        await self._inner.after_attempt(permit, usage, request_id=request_id)

    async def after_failed_attempt(self, permit: AttemptPermit, error: BaseException) -> None:
        reservation = self._require_reservation(permit)
        try:
            self._ledger.fail(
                reservation.attempt_id,
                error_class=type(error).__name__,
                uncertain_reason=(
                    "provider_timeout" if isinstance(error, ProviderTimeoutError) else None
                ),
                timeout=isinstance(error, ProviderTimeoutError),
            )
            if self._diagnostics is not None:
                self._diagnostics.record_provider_failure(
                    reservation.attempt_id, type(error).__name__
                )
        finally:
            self._clear_context()
        await self._inner.after_failed_attempt(permit, error)

    def abandon(self, reason: str) -> None:
        """Record an unconfirmed attempt when a send path ended abnormally."""
        reservation = self._reservation
        if reservation is not None:
            self._ledger.fail(
                reservation.attempt_id,
                error_class="abandoned_attempt",
                uncertain_reason=reason,
            )
            self._ledger.stop(reason)
            if self._diagnostics is not None:
                self._diagnostics.record_provider_failure(
                    reservation.attempt_id, "abandoned_attempt"
                )
            self._reservation = None
        self._clear_context()

    def note_terminal_failure(self, error: BaseException) -> None:
        """Stop the batch after the Provider's final failure, not on retryable tries."""
        if isinstance(error, BudgetExceededError | DeadlineExceededError):
            return
        if isinstance(error, ProviderError):
            self._ledger.stop(f"provider_terminal_failure:{error.code}")
        elif isinstance(error, BaseException):
            self._ledger.stop(f"acceptance_terminal_failure:{type(error).__name__}")

    def _require_reservation(self, permit: AttemptPermit) -> Reservation:
        reservation = self._reservation
        if reservation is None or self._permit is None:
            raise BudgetExceededError("no acceptance reservation for attempt")
        # QwenProvider passes back the inner RunBudgetGuard permit; the batch
        # reservation has its own independent attempt_id.
        if self._permit.attempt_id != permit.attempt_id:
            raise BudgetExceededError("acceptance reservation does not match permit")
        return reservation

    def _clear_context(self) -> None:
        if self._context_token is not None:
            current_attempt.reset(self._context_token)
            self._context_token = None
        self._reservation = None
        self._permit = None


__all__ = ["AcceptanceAttemptGuard", "request_fingerprint"]
