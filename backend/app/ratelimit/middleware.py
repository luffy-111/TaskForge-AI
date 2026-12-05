"""Pre-body IP rate-limit middleware and response-header injection."""

from __future__ import annotations

import logging
from typing import cast

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import Settings
from app.core.responses import failure
from app.ratelimit.decision import RateLimitDecision, RateLimitUnavailable
from app.ratelimit.headers import rate_limit_headers
from app.ratelimit.identity import normalize_ip
from app.ratelimit.policies import resolve_ip_policy, route_path, should_apply_ip_limit
from app.ratelimit.service import RateLimitService

logger = logging.getLogger(__name__)


class IPRateLimitMiddleware:
    """Authenticate-before-body-IP protection using Redis, without a fallback."""

    def __init__(self, app: ASGIApp, *, settings: Settings) -> None:
        self.app = app
        self.settings = settings

    def _service(self, scope: Scope) -> RateLimitService | None:
        app = scope.get("app")
        state = getattr(app, "state", None)
        service = getattr(state, "rate_limit", None)
        return cast(RateLimitService | None, service)

    async def _send_error(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        *,
        status_code: int,
        code: int,
        message: str,
        headers: dict[str, str] | None = None,
    ) -> None:
        response = JSONResponse(
            status_code=status_code,
            content=failure(code, message),
            headers=headers,
        )
        try:
            await response(scope, receive, send)
        except Exception:  # noqa: BLE001 - client may already be gone
            logger.debug("rate_limit_error_response_failed", exc_info=True)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self.settings.rate_limit_enabled:
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "")).upper()
        path = route_path(scope)
        if not should_apply_ip_limit(method, path):
            await self.app(scope, receive, send)
            return

        service = self._service(scope)
        if service is None or not service.enabled:
            await self.app(scope, receive, send)
            return

        policy = resolve_ip_policy(method, path, service.policies)
        try:
            decision = await service.evaluate(policy, normalize_ip(scope.get("client")))
        except RateLimitUnavailable:
            await self._send_error(
                scope,
                receive,
                send,
                status_code=503,
                code=50301,
                message="Rate limiting is temporarily unavailable",
            )
            return

        if not decision.allowed:
            await self._send_error(
                scope,
                receive,
                send,
                status_code=429,
                code=42901,
                message="Too many requests",
                headers=rate_limit_headers(decision, include_retry_after=True),
            )
            return

        state = scope.setdefault("state", {})
        state["rate_limit_decision"] = decision

        async def wrapped_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                decision = cast(
                    RateLimitDecision | None,
                    state.get("rate_limit_decision"),
                )
                if decision is not None and decision.headers_enabled:
                    existing = {name.lower() for name, _ in message.get("headers", [])}
                    additions = [
                        (name.lower().encode("latin-1"), value.encode("latin-1"))
                        for name, value in rate_limit_headers(decision).items()
                        if name.lower().encode("latin-1") not in existing
                    ]
                    if additions:
                        message = dict(message)
                        message["headers"] = list(message.get("headers", [])) + additions
            await send(message)

        await self.app(scope, receive, wrapped_send)


__all__ = ["IPRateLimitMiddleware"]
