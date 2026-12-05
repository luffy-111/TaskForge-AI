"""Rate-limit decision value objects."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    limit: int
    remaining: int
    reset_at_ms: int
    retry_after_ms: int
    policy_name: str
    headers_enabled: bool = True


class RateLimitUnavailable(Exception):
    """Redis could not provide a decision and the policy is fail-closed."""


class RateLimitProtocolError(Exception):
    """Redis executed the script but returned an unusable decision shape.

    This is distinct from transport/infrastructure failures: it means the
    limiter cannot trust the backend protocol contract. It is handled with the
    frozen fail-open/fail-closed policy but is counted and logged separately so
    a real defect is never silently indistinguishable from a network outage.
    """


__all__ = ["RateLimitDecision", "RateLimitProtocolError", "RateLimitUnavailable"]
