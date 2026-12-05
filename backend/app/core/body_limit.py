"""Pure ASGI request body size and read-time protection (Batch 03-B-A1).

The middleware runs before FastAPI's router and therefore before FastAPI calls
``Request.body()``. It never reads or buffers the request body itself: it wraps
``receive``, counts the bytes FastAPI actually consumes, and passes every ASGI
message through unchanged.

Limits are resolved from method + path. Unknown routes use the conservative
default limit so an unrecognised path cannot become a larger-body bypass.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import Settings
from app.core.responses import failure

logger = logging.getLogger(__name__)

BODY_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


class BodyLimitExceeded(HTTPException):
    """The request body exceeded the resolved endpoint limit.

    This deliberately subclasses Starlette's HTTPException. FastAPI re-raises
    HTTPException from its request-body reader instead of converting it to a
    generic HTTP 400, so the targeted exception handler can return 413/41301.
    """

    def __init__(self) -> None:
        super().__init__(status_code=413, detail="Request body too large")


class BodyLimitTimeout(HTTPException):
    """The request body did not arrive within the idle or total read budget.

    See ``BodyLimitExceeded`` for why this is an HTTPException subclass.
    """

    def __init__(self) -> None:
        super().__init__(status_code=408, detail="Request body read timeout")


_AUTH_PATHS = frozenset(
    {
        "/api/v1/auth/register",
        "/api/v1/auth/register/",
        "/api/v1/auth/login",
        "/api/v1/auth/login/",
        "/api/v1/auth/refresh",
        "/api/v1/auth/refresh/",
        "/api/v1/auth/logout",
        "/api/v1/auth/logout/",
    }
)
_TASK_CREATE_PATHS = frozenset({"/api/v1/tasks", "/api/v1/tasks/"})
_CONVERSATION_CREATE_PATHS = frozenset({"/api/v1/conversations", "/api/v1/conversations/"})


class _InvalidBodyFraming(Exception):
    """The request framing is ambiguous or uses an unsupported encoding."""


@dataclass(frozen=True)
class _BodyHeaders:
    content_length: int | None
    chunked: bool


def _parse_body_headers(scope: Scope) -> _BodyHeaders:
    """Validate Content-Length / Transfer-Encoding / Content-Encoding.

    Only the framing forms this application can safely interpret are accepted.
    Duplicate Content-Length, Transfer-Encoding plus Content-Length, non-chunked
    transfer codings and compressed request bodies are rejected before any body
    bytes are read.
    """
    content_lengths: list[bytes] = []
    transfer_encodings: list[bytes] = []
    content_encodings: list[bytes] = []

    for name, value in scope.get("headers", []):
        lowered = name.lower()
        if lowered == b"content-length":
            content_lengths.append(value)
        elif lowered == b"transfer-encoding":
            transfer_encodings.append(value)
        elif lowered == b"content-encoding":
            content_encodings.append(value)

    if len(content_lengths) > 1:
        raise _InvalidBodyFraming("duplicate content-length")

    content_length: int | None = None
    if content_lengths:
        raw = content_lengths[0].strip()
        # Reject signs, whitespace, empty values and absurdly long digit strings.
        if not raw or len(raw) > 20 or not raw.isdigit():
            raise _InvalidBodyFraming("invalid content-length")
        content_length = int(raw)

    if transfer_encodings:
        tokens: list[bytes] = []
        for value in transfer_encodings:
            tokens.extend(token.strip().lower() for token in value.split(b",") if token.strip())
        if tokens != [b"chunked"]:
            raise _InvalidBodyFraming("unsupported transfer-encoding")
        if content_length is not None:
            raise _InvalidBodyFraming("transfer-encoding with content-length")

    for value in content_encodings:
        for token in value.split(b","):
            if token.strip().lower() != b"identity":
                raise _InvalidBodyFraming("unsupported content-encoding")

    return _BodyHeaders(content_length=content_length, chunked=bool(transfer_encodings))


def _is_approval_decision(path: str) -> bool:
    parts = path.strip("/").split("/")
    if len(parts) != 5:
        return False
    if parts[0] != "api" or parts[1] != "v1" or parts[2] != "approvals":
        return False
    if parts[4] not in {"approve", "reject"}:
        return False
    try:
        uuid.UUID(parts[3])
    except ValueError:
        return False
    return True


def _route_path(scope: Scope) -> str:
    """Return the path Starlette routes on, removing a valid root_path prefix.

    This mirrors ``starlette._utils.get_route_path`` exactly, including the
    segment boundary check: a string prefix such as ``/prefix`` must not strip
    from ``/prefix-other``. The ASGI server owns ``root_path``; request headers
    cannot change it.
    """
    path = str(scope.get("path", ""))
    root_path = str(scope.get("root_path", "") or "")
    if not root_path or not path.startswith(root_path):
        return path
    if path == root_path:
        return ""
    if path[len(root_path)] == "/":
        return path[len(root_path) :]
    return path


def _resolve_limit(settings: Settings, method: str, path: str) -> int:
    if method == "POST":
        if path in _AUTH_PATHS:
            return settings.body_limit_auth_bytes
        if path in _TASK_CREATE_PATHS:
            return settings.body_limit_task_create_bytes
        if path in _CONVERSATION_CREATE_PATHS:
            return settings.body_limit_conversation_bytes
        if _is_approval_decision(path):
            return settings.body_limit_approval_bytes
    return settings.body_limit_default_bytes


def _should_close_connection(scope: Scope) -> bool:
    # HTTP/2 forbids the Connection header. Only HTTP/1.x may use it.
    return scope.get("http_version", "1.1") in {"1.0", "1.1"}


async def _send_error(
    scope: Scope,
    receive: Receive,
    send: Send,
    *,
    status_code: int,
    code: int,
    message: str,
) -> None:
    headers: dict[str, str] = {}
    if _should_close_connection(scope):
        headers["Connection"] = "close"
    response = JSONResponse(
        status_code=status_code,
        content=failure(code, message),
        headers=headers,
    )
    try:
        await response(scope, receive, send)
    except Exception:  # noqa: BLE001 - the client may already be gone
        logger.debug("body_limit_error_response_failed", exc_info=True)


def _log_rejection(scope: Scope, status_code: int) -> None:
    logger.warning(
        "body_limit_rejected",
        extra={
            "extra_fields": {
                "method": scope.get("method"),
                "path": scope.get("path"),
                "status_code": status_code,
            }
        },
    )


class _BodyReadState:
    """Per-request receive wrapper; no body buffering or copying."""

    def __init__(
        self,
        *,
        receive: Receive,
        limit_bytes: int,
        idle_timeout_seconds: float,
        total_timeout_seconds: float,
    ) -> None:
        self._receive = receive
        self._limit_bytes = limit_bytes
        self._idle_timeout = idle_timeout_seconds
        self._total_timeout = total_timeout_seconds
        self._started_at = time.monotonic()
        self._last_activity = self._started_at
        self._received = 0
        self._body_complete = False
        self.response_started = False

    async def receive(self) -> Message:
        if self._body_complete:
            return await self._receive()

        now = time.monotonic()
        elapsed = now - self._started_at
        if elapsed >= self._total_timeout:
            raise BodyLimitTimeout

        idle_remaining = self._idle_timeout - (now - self._last_activity)
        total_remaining = self._total_timeout - elapsed
        timeout = min(idle_remaining, total_remaining)
        if timeout <= 0:
            raise BodyLimitTimeout

        try:
            message = await asyncio.wait_for(self._receive(), timeout=timeout)
        except TimeoutError as exc:
            raise BodyLimitTimeout from exc

        if message["type"] == "http.request":
            body = message.get("body", b"")
            if body:
                self._received += len(body)
                if self._received > self._limit_bytes:
                    raise BodyLimitExceeded
            self._last_activity = time.monotonic()
            if not message.get("more_body", False):
                self._body_complete = True
        elif message["type"] == "http.disconnect":
            # Pass the disconnect through; downstream decides how to handle it.
            self._body_complete = True
        return message


class BodyLimitMiddleware:
    """Enforce request body size and read-time budgets before the router."""

    def __init__(self, app: ASGIApp, *, settings: Settings) -> None:
        self.app = app
        self.settings = settings

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self.settings.body_limit_enabled:
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "")).upper()
        try:
            headers = _parse_body_headers(scope)
        except _InvalidBodyFraming:
            _log_rejection(scope, 400)
            await _send_error(
                scope,
                receive,
                send,
                status_code=400,
                code=40001,
                message="Invalid request headers",
            )
            return

        # GET/HEAD/OPTIONS without a body are passed through untouched. This
        # keeps SSE and ordinary reads out of the body budget entirely.
        if method not in BODY_METHODS and headers.content_length is None and not headers.chunked:
            await self.app(scope, receive, send)
            return

        path = _route_path(scope)
        limit_bytes = _resolve_limit(self.settings, method, path)

        if headers.content_length is not None and headers.content_length > limit_bytes:
            _log_rejection(scope, 413)
            await _send_error(
                scope,
                receive,
                send,
                status_code=413,
                code=41301,
                message="Request body too large",
            )
            return

        state = _BodyReadState(
            receive=receive,
            limit_bytes=limit_bytes,
            idle_timeout_seconds=self.settings.body_read_idle_timeout_seconds,
            total_timeout_seconds=self.settings.body_read_total_timeout_seconds,
        )

        async def wrapped_receive() -> Message:
            return await state.receive()

        async def wrapped_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                state.response_started = True
            await send(message)

        try:
            await self.app(scope, wrapped_receive, wrapped_send)
        except BodyLimitExceeded:
            if state.response_started:
                # A response is already on the wire; never fabricate a second
                # response. Let the server close the connection.
                raise
            _log_rejection(scope, 413)
            await _send_error(
                scope,
                receive,
                send,
                status_code=413,
                code=41301,
                message="Request body too large",
            )
        except BodyLimitTimeout:
            if state.response_started:
                raise
            _log_rejection(scope, 408)
            await _send_error(
                scope,
                receive,
                send,
                status_code=408,
                code=40001,
                message="Request body read timeout",
            )


__all__ = ["BODY_METHODS", "BodyLimitExceeded", "BodyLimitMiddleware", "BodyLimitTimeout"]
