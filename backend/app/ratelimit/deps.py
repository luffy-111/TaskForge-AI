"""Authenticated user-level rate limiting dependency."""

from __future__ import annotations

import uuid
from typing import cast

from fastapi import Request

from app.core.exceptions import RateLimitedError, ServiceUnavailableError
from app.ratelimit.decision import RateLimitUnavailable
from app.ratelimit.policies import resolve_user_policy, route_path
from app.ratelimit.service import RateLimitService


def _service(request: Request) -> RateLimitService | None:
    service = getattr(request.app.state, "rate_limit", None)
    if service is None or not service.enabled:
        return None
    return cast(RateLimitService, service)


async def enforce_user_rate_limit(request: Request, user_id: uuid.UUID) -> None:
    """Run once per authenticated request, before the endpoint/Service body."""
    service = _service(request)
    if service is None:
        return
    policy = resolve_user_policy(
        request.method,
        route_path(request.scope),
        service.policies,
    )
    try:
        decision = await service.evaluate(policy, str(user_id))
    except RateLimitUnavailable as exc:
        request.state.rate_limit_decision = None
        raise ServiceUnavailableError("Rate limiting is temporarily unavailable") from exc

    request.state.rate_limit_decision = decision if decision.headers_enabled else None
    if not decision.allowed:
        raise RateLimitedError("Too many requests")


__all__ = ["enforce_user_rate_limit"]
