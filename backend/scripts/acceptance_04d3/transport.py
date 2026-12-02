"""Last-mile HTTP transport audit for 04-D-3 acceptance.

A request may leave the process only when the Provider wrapper has an active
attempt reservation. The transport rejects unregistered requests, enforces the
single-use reservation, and validates method/URL/model before sending.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from typing import Any

import httpx
from scripts.acceptance_04d3.context import current_attempt
from scripts.acceptance_04d3.diagnostics import ProviderDiagnostics
from scripts.acceptance_04d3.ledger import AcceptanceLedger
from scripts.acceptance_04d3.policy import AcceptanceTransportError


class AuditedTransport(httpx.AsyncBaseTransport):
    def __init__(
        self,
        inner: httpx.AsyncBaseTransport,
        *,
        ledger: AcceptanceLedger,
        diagnostics: ProviderDiagnostics | None = None,
    ) -> None:
        self._inner = inner
        self._ledger = ledger
        self._diagnostics = diagnostics
        self.transport_attempts = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        context = current_attempt.get()
        if context is None:
            self._ledger.record_blocked_reason("unregistered_transport_request")
            raise AcceptanceTransportError("unregistered HTTP request has no reservation")

        reservation = context.reservation
        if context.ledger is not self._ledger:
            self._ledger.record_blocked_reason("foreign_ledger")
            raise AcceptanceTransportError("HTTP request uses another acceptance ledger")
        if request.method != "POST":
            self._reject_attempt(reservation.attempt_id, "method_not_allowed")
            raise AcceptanceTransportError("only POST is allowed")
        if str(request.url) != context.allowed_url:
            self._reject_attempt(reservation.attempt_id, "url_not_allowed")
            raise AcceptanceTransportError("HTTP target is not the authorized endpoint")
        try:
            payload: Any = json.loads(request.content)
        except ValueError as exc:
            self._reject_attempt(reservation.attempt_id, "invalid_json_body")
            raise AcceptanceTransportError("request body is not JSON") from exc
        if not isinstance(payload, dict) or payload.get("model") != context.allowed_model:
            self._reject_attempt(reservation.attempt_id, "model_not_allowed")
            raise AcceptanceTransportError("request model is not authorized")
        if context.allowed_path not in str(request.url):
            self._reject_attempt(reservation.attempt_id, "path_not_allowed")
            raise AcceptanceTransportError("request path is not authorized")

        # Claim the reservation atomically. The second use of the same
        # reservation is rejected before a second HTTP send.
        self._ledger.mark_sent(reservation.attempt_id)
        self.transport_attempts += 1
        started_at = datetime.now(UTC)
        started_monotonic = time.monotonic()
        if self._diagnostics is not None:
            self._diagnostics.record_transport_started(
                reservation.attempt_id, started_at.isoformat()
            )
        try:
            response = await self._inner.handle_async_request(request)
        except BaseException as exc:
            finished_at = datetime.now(UTC)
            elapsed_ms = round((time.monotonic() - started_monotonic) * 1000, 3)
            self._ledger.fail(
                reservation.attempt_id,
                error_class=type(exc).__name__,
                uncertain_reason="transport_error",
            )
            if self._diagnostics is not None:
                self._diagnostics.record_transport_finished(
                    reservation.attempt_id,
                    finished_at=finished_at.isoformat(),
                    elapsed_ms=elapsed_ms,
                    error_class=type(exc).__name__,
                )
            raise
        finished_at = datetime.now(UTC)
        elapsed_ms = round((time.monotonic() - started_monotonic) * 1000, 3)
        if self._diagnostics is not None:
            self._diagnostics.record_transport_finished(
                reservation.attempt_id,
                finished_at=finished_at.isoformat(),
                elapsed_ms=elapsed_ms,
            )
        self._ledger.record_response(reservation.attempt_id, response.status_code)
        if self._diagnostics is not None:
            self._diagnostics.record_http(reservation.attempt_id, response.status_code)
        if 300 <= response.status_code < 400:
            self._ledger.fail(
                reservation.attempt_id,
                error_class="redirect_rejected",
                uncertain_reason="redirect_not_followed",
            )
            self._ledger.stop("redirect_not_followed")
            raise AcceptanceTransportError("redirect responses are not allowed")
        return response

    def _reject_attempt(self, attempt_id: str, reason: str) -> None:
        self._ledger.fail(
            attempt_id,
            error_class=reason,
            uncertain_reason=reason,
        )
        self._ledger.stop(reason)

    async def aclose(self) -> None:
        await self._inner.aclose()


__all__ = ["AuditedTransport"]
