"""Public rate-limit response headers."""

from __future__ import annotations

import math

from app.ratelimit.decision import RateLimitDecision


def retry_after_seconds(decision: RateLimitDecision) -> int:
    return max(1, math.ceil(decision.retry_after_ms / 1000))


def rate_limit_headers(
    decision: RateLimitDecision, *, include_retry_after: bool = False
) -> dict[str, str]:
    """Build headers only from a real Redis decision."""
    if not decision.headers_enabled:
        return {}
    headers = {
        "X-RateLimit-Limit": str(decision.limit),
        "X-RateLimit-Remaining": str(max(0, decision.remaining)),
        "X-RateLimit-Reset": str(max(0, (decision.reset_at_ms + 999) // 1000)),
    }
    if include_retry_after and not decision.allowed:
        headers["Retry-After"] = str(retry_after_seconds(decision))
    return headers


__all__ = ["rate_limit_headers", "retry_after_seconds"]
