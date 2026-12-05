"""Application-level rate-limit service with bounded Redis failure handling."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass

from redis import exceptions as redis_exceptions
from redis.exceptions import RedisError

from app.core.config import Settings
from app.ratelimit.backend import RateLimitBackend, RedisRateLimitBackend
from app.ratelimit.decision import (
    RateLimitDecision,
    RateLimitProtocolError,
    RateLimitUnavailable,
)
from app.ratelimit.policies import Policy, PolicyRegistry, build_policy_registry

logger = logging.getLogger(__name__)


@dataclass
class _CircuitState:
    state: str = "closed"
    failures: int = 0
    opened_at: float = 0.0
    half_open_inflight: int = 0
    generation: int = 0


@dataclass(frozen=True)
class _AttemptTicket:
    """Identifies which circuit generation an in-flight backend call belongs to."""

    generation: int
    half_open: bool


class RateLimitService:
    """Process-level coordinator; Redis remains the only quota authority.

    Circuit transitions are synchronous: no await happens between reading and
    writing the state, so cancellation cannot leave a partially updated state
    and the Redis I/O is never performed while holding a lock. The service is
    single-process/single-event-loop by architecture (ADR-frozen single worker);
    it is not shared across loops or threads.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        backend: RateLimitBackend | None = None,
    ) -> None:
        self.enabled = settings.rate_limit_enabled
        self.policies: PolicyRegistry = build_policy_registry(settings)
        self._backend = (
            backend
            if backend is not None
            else (RedisRateLimitBackend(settings) if self.enabled else None)
        )
        self._io_timeout = settings.rate_limit_redis_io_timeout_seconds
        self._failure_threshold = settings.rate_limit_circuit_failure_threshold
        self._open_seconds = settings.rate_limit_circuit_open_seconds
        self._half_open_max = settings.rate_limit_circuit_half_open_max_calls
        self._log_interval = settings.rate_limit_failure_log_interval_seconds
        self._circuit = _CircuitState()
        self._last_failure_log = 0.0
        self.failure_count = 0
        self.degraded_count = 0
        self.rejection_count = 0
        self.protocol_error_count = 0

    def _allow_attempt(self) -> _AttemptTicket | None:
        now = time.monotonic()
        if self._circuit.state == "closed":
            return _AttemptTicket(self._circuit.generation, half_open=False)
        if self._circuit.state == "open":
            if now - self._circuit.opened_at < self._open_seconds:
                return None
            self._circuit.state = "half_open"
            self._circuit.half_open_inflight = 1
            return _AttemptTicket(self._circuit.generation, half_open=True)
        if self._circuit.half_open_inflight >= self._half_open_max:
            return None
        self._circuit.half_open_inflight += 1
        return _AttemptTicket(self._circuit.generation, half_open=True)

    def _record_success(self, ticket: _AttemptTicket) -> None:
        if ticket.generation != self._circuit.generation:
            return
        if ticket.half_open:
            if self._circuit.state != "half_open":
                return
            self._circuit.state = "closed"
            self._circuit.failures = 0
            self._circuit.half_open_inflight = 0
            return
        if self._circuit.state == "closed":
            self._circuit.failures = 0

    def _record_failure(self, ticket: _AttemptTicket) -> None:
        if ticket.generation != self._circuit.generation:
            return
        now = time.monotonic()
        if ticket.half_open:
            if self._circuit.state != "half_open":
                return
            self._circuit.state = "open"
            self._circuit.opened_at = now
            self._circuit.half_open_inflight = 0
            self._circuit.generation += 1
            return
        if self._circuit.state != "closed":
            return
        self._circuit.failures += 1
        if self._circuit.failures >= self._failure_threshold:
            self._circuit.state = "open"
            self._circuit.opened_at = now
            self._circuit.half_open_inflight = 0
            self._circuit.generation += 1

    def _cancel_attempt(self, ticket: _AttemptTicket) -> None:
        """Release a cancelled attempt.

        A cancelled half-open probe deterministically re-opens the circuit for
        one bounded recovery interval, so the single probe slot is never stuck
        in ``half_open`` and probes cannot storm immediately after cancellation.
        Non-probe cancellations do not change the circuit.
        """
        if ticket.generation != self._circuit.generation:
            return
        if not ticket.half_open:
            return
        if self._circuit.state != "half_open":
            return
        self._circuit.state = "open"
        self._circuit.opened_at = time.monotonic()
        self._circuit.half_open_inflight = 0
        self._circuit.generation += 1

    def _log_failure(self, policy: Policy, exc: Exception, category: str) -> None:
        now = time.monotonic()
        if now - self._last_failure_log < self._log_interval:
            return
        self._last_failure_log = now
        logger.warning(
            "rate_limit_redis_failure",
            extra={
                "extra_fields": {
                    "policy": policy.name,
                    "failure_type": type(exc).__name__,
                    "failure_category": category,
                    "circuit_state": self._circuit.state,
                }
            },
        )

    def _failure(
        self,
        policy: Policy,
        exc: Exception | None,
        *,
        category: str | None = None,
    ) -> RateLimitDecision:
        self.failure_count += 1
        if category == "protocol":
            self.protocol_error_count += 1
        if exc is not None:
            self._log_failure(policy, exc, category or "infra")
        if policy.fail_open:
            self.degraded_count += 1
            return RateLimitDecision(
                allowed=True,
                limit=policy.limit,
                remaining=0,
                reset_at_ms=0,
                retry_after_ms=0,
                policy_name=policy.name,
                headers_enabled=False,
            )
        raise RateLimitUnavailable("rate limit backend unavailable") from exc

    async def evaluate(self, policy: Policy, subject: str) -> RateLimitDecision:
        if not self.enabled or self._backend is None:
            return RateLimitDecision(
                allowed=True,
                limit=policy.limit,
                remaining=0,
                reset_at_ms=0,
                retry_after_ms=0,
                policy_name=policy.name,
                headers_enabled=False,
            )

        ticket = self._allow_attempt()
        if ticket is None:
            return self._failure(policy, None)

        try:
            decision = await asyncio.wait_for(
                self._backend.evaluate(policy, subject),
                timeout=self._io_timeout * 2 + 0.05,
            )
        except asyncio.CancelledError:
            # Cancellation always propagates; the ticket (if a probe) is released
            # synchronously without awaiting anything cancel-unsafe.
            self._cancel_attempt(ticket)
            raise
        except (RateLimitProtocolError, redis_exceptions.ResponseError) as exc:
            # Script/runtime or response-shape defects are tracked separately from
            # transport outages; the frozen fail-open/fail-closed policy still
            # applies, but they are never silently indistinguishable from a
            # network failure.
            self._record_failure(ticket)
            return self._failure(policy, exc, category="protocol")
        except (RedisError, TimeoutError, OSError) as exc:
            self._record_failure(ticket)
            return self._failure(policy, exc, category="infra")
        except BaseException:
            # Unexpected programming errors must not be disguised as a Redis
            # outage. Release a half-open probe slot, then surface the failure.
            self._cancel_attempt(ticket)
            raise
        self._record_success(ticket)
        if not decision.allowed:
            self.rejection_count += 1
        return decision

    async def close(self) -> None:
        if self._backend is not None:
            await self._backend.close()


def build_rate_limit_service(settings: Settings) -> RateLimitService:
    return RateLimitService(settings)


__all__ = ["RateLimitService", "build_rate_limit_service"]
