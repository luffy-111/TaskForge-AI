"""Unit tests for the pure ASGI BodyLimitMiddleware (Batch 03-B-A1)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterable

import pytest
from pydantic import ValidationError
from starlette.types import Message, Receive, Scope, Send

from app.core.body_limit import BodyLimitExceeded, BodyLimitMiddleware, _resolve_limit, _route_path
from app.core.config import Settings

TASK_PATH = "/api/v1/tasks"


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "environment": "test",
        "jwt_secret_key": "test-secret-key-0123456789abcdef0123456789abcdef",
        "body_limit_enabled": True,
        "body_limit_auth_bytes": 10,
        "body_limit_default_bytes": 10,
        "body_limit_task_create_bytes": 10,
        "body_limit_conversation_bytes": 10,
        "body_limit_approval_bytes": 10,
        "body_read_idle_timeout_seconds": 1.0,
        "body_read_total_timeout_seconds": 5.0,
    }
    base.update(overrides)
    return Settings(_env_file=None, **base)  # type: ignore[arg-type]


def _scope(
    *,
    method: str = "POST",
    path: str = TASK_PATH,
    headers: Iterable[tuple[str, str]] = (),
    http_version: str = "1.1",
) -> Scope:
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": http_version,
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (name.lower().encode("latin-1"), value.encode("latin-1")) for name, value in headers
        ],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }


def _receive_from(messages: list[Message]) -> Receive:
    async def receive() -> Message:
        if messages:
            return messages.pop(0)
        return {"type": "http.disconnect"}

    return receive


def _request_messages(*chunks: bytes, more_body: bool = False) -> list[Message]:
    messages: list[Message] = []
    for index, chunk in enumerate(chunks):
        is_last = index == len(chunks) - 1
        messages.append(
            {
                "type": "http.request",
                "body": chunk,
                "more_body": more_body or not is_last,
            }
        )
    if not messages:
        messages.append({"type": "http.request", "body": b"", "more_body": False})
    return messages


class _ReadAllApp:
    def __init__(self) -> None:
        self.called = False
        self.body = b""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.called = True
        chunks: list[bytes] = []
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                break
            if message["type"] == "http.request":
                chunks.append(message.get("body", b""))
                if not message.get("more_body", False):
                    break
        self.body = b"".join(chunks)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})


class _SpyApp:
    def __init__(self) -> None:
        self.called = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.called = True
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})


class _EarlyResponseApp:
    def __init__(self) -> None:
        self.sent_start = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.sent_start = True
        await send({"type": "http.response.start", "status": 200, "headers": []})
        # This receive raises once the body budget is exceeded.
        await receive()
        await send({"type": "http.response.body", "body": b"ok"})


def _start_status(sent: list[Message]) -> int:
    for message in sent:
        if message["type"] == "http.response.start":
            return int(message["status"])
    raise AssertionError("no response start message")


def _response_body(sent: list[Message]) -> bytes:
    return b"".join(
        message.get("body", b"") for message in sent if message["type"] == "http.response.body"
    )


def _header_map(sent: list[Message]) -> dict[str, str]:
    for message in sent:
        if message["type"] == "http.response.start":
            return {
                name.decode("latin-1").lower(): value.decode("latin-1")
                for name, value in message["headers"]
            }
    raise AssertionError("no response start message")


async def _call(
    app: BodyLimitMiddleware,
    *,
    scope: Scope | None = None,
    messages: list[Message] | None = None,
) -> list[Message]:
    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    await app(
        scope or _scope(),
        _receive_from(messages if messages is not None else _request_messages(b"x" * 10)),
        send,
    )
    return sent


@pytest.mark.asyncio
async def test_content_length_equal_to_limit_is_allowed() -> None:
    downstream = _ReadAllApp()
    app = BodyLimitMiddleware(downstream, settings=_settings())
    sent = await _call(
        app,
        messages=_request_messages(b"x" * 10),
        scope=_scope(headers=[("content-length", "10")]),
    )
    assert _start_status(sent) == 200
    assert downstream.called is True
    assert downstream.body == b"x" * 10


@pytest.mark.asyncio
async def test_content_length_over_limit_rejected_before_downstream() -> None:
    downstream = _SpyApp()
    app = BodyLimitMiddleware(downstream, settings=_settings())
    sent = await _call(
        app,
        messages=[],
        scope=_scope(headers=[("content-length", "11")]),
    )
    assert _start_status(sent) == 413
    assert _header_map(sent)["connection"] == "close"
    assert json.loads(_response_body(sent))["code"] == 41301
    assert downstream.called is False


@pytest.mark.asyncio
async def test_missing_content_length_is_counted_from_actual_chunks() -> None:
    downstream = _ReadAllApp()
    app = BodyLimitMiddleware(downstream, settings=_settings())
    sent = await _call(app, messages=_request_messages(b"12345", b"67890"))
    assert _start_status(sent) == 200
    assert downstream.body == b"1234567890"


@pytest.mark.asyncio
async def test_chunked_transfer_under_limit_is_allowed() -> None:
    downstream = _ReadAllApp()
    app = BodyLimitMiddleware(downstream, settings=_settings())
    sent = await _call(
        app,
        messages=_request_messages(b"1234", b"5678"),
        scope=_scope(headers=[("transfer-encoding", "chunked")]),
    )
    assert _start_status(sent) == 200
    assert downstream.body == b"12345678"


@pytest.mark.asyncio
async def test_chunked_transfer_over_limit_is_rejected() -> None:
    downstream = _ReadAllApp()
    app = BodyLimitMiddleware(downstream, settings=_settings())
    sent = await _call(
        app,
        messages=_request_messages(b"123456", b"123456"),
        scope=_scope(headers=[("transfer-encoding", "chunked")]),
    )
    assert _start_status(sent) == 413
    assert json.loads(_response_body(sent))["code"] == 41301


@pytest.mark.asyncio
async def test_duplicate_content_length_is_rejected() -> None:
    downstream = _SpyApp()
    app = BodyLimitMiddleware(downstream, settings=_settings())
    sent = await _call(
        app,
        messages=[],
        scope=_scope(headers=[("content-length", "1"), ("content-length", "1")]),
    )
    assert _start_status(sent) == 400
    assert json.loads(_response_body(sent))["code"] == 40001
    assert downstream.called is False


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["-1", "+1", "abc", "", "1.0", "1e3", " 1 2 "])
async def test_invalid_content_length_is_rejected(value: str) -> None:
    downstream = _SpyApp()
    app = BodyLimitMiddleware(downstream, settings=_settings())
    sent = await _call(
        app,
        messages=[],
        scope=_scope(headers=[("content-length", value)]),
    )
    assert _start_status(sent) == 400
    assert json.loads(_response_body(sent))["code"] == 40001
    assert downstream.called is False


@pytest.mark.asyncio
async def test_transfer_encoding_with_content_length_is_rejected() -> None:
    downstream = _SpyApp()
    app = BodyLimitMiddleware(downstream, settings=_settings())
    sent = await _call(
        app,
        messages=[],
        scope=_scope(headers=[("transfer-encoding", "chunked"), ("content-length", "10")]),
    )
    assert _start_status(sent) == 400
    assert downstream.called is False


@pytest.mark.asyncio
async def test_unsupported_transfer_encoding_is_rejected() -> None:
    downstream = _SpyApp()
    app = BodyLimitMiddleware(downstream, settings=_settings())
    sent = await _call(
        app,
        messages=[],
        scope=_scope(headers=[("transfer-encoding", "gzip")]),
    )
    assert _start_status(sent) == 400


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["gzip", "deflate", "br", "gzip, identity"])
async def test_unsupported_content_encoding_is_rejected(value: str) -> None:
    downstream = _SpyApp()
    app = BodyLimitMiddleware(downstream, settings=_settings())
    sent = await _call(
        app,
        messages=[],
        scope=_scope(headers=[("content-encoding", value)]),
    )
    assert _start_status(sent) == 400
    assert json.loads(_response_body(sent))["code"] == 40001


@pytest.mark.asyncio
async def test_identity_content_encoding_is_allowed() -> None:
    downstream = _ReadAllApp()
    app = BodyLimitMiddleware(downstream, settings=_settings())
    sent = await _call(
        app,
        messages=_request_messages(b"12345"),
        scope=_scope(headers=[("content-encoding", "identity")]),
    )
    assert _start_status(sent) == 200


@pytest.mark.asyncio
async def test_empty_body_is_allowed() -> None:
    downstream = _ReadAllApp()
    app = BodyLimitMiddleware(downstream, settings=_settings())
    sent = await _call(
        app,
        messages=_request_messages(),
        scope=_scope(headers=[("content-length", "0")]),
    )
    assert _start_status(sent) == 200
    assert downstream.body == b""


@pytest.mark.asyncio
async def test_multiple_chunks_accumulate_across_the_limit() -> None:
    downstream = _ReadAllApp()
    app = BodyLimitMiddleware(downstream, settings=_settings())
    sent = await _call(
        app,
        messages=_request_messages(b"123", b"456", b"789", b"12"),
    )
    assert _start_status(sent) == 413


@pytest.mark.asyncio
async def test_idle_timeout_returns_408() -> None:
    async def slow_receive() -> Message:
        await asyncio.sleep(1)
        return {"type": "http.request", "body": b"x", "more_body": False}

    downstream = _ReadAllApp()
    app = BodyLimitMiddleware(
        downstream,
        settings=_settings(
            body_read_idle_timeout_seconds=0.01,
            body_read_total_timeout_seconds=1.0,
        ),
    )
    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    await app(_scope(), slow_receive, send)
    assert _start_status(sent) == 408
    assert json.loads(_response_body(sent))["code"] == 40001


@pytest.mark.asyncio
async def test_total_timeout_returns_408() -> None:
    async def slow_stream() -> Message:
        await asyncio.sleep(0.02)
        return {"type": "http.request", "body": b"x", "more_body": True}

    downstream = _ReadAllApp()
    app = BodyLimitMiddleware(
        downstream,
        settings=_settings(
            body_read_idle_timeout_seconds=0.05,
            body_read_total_timeout_seconds=0.05,
        ),
    )
    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    await app(_scope(), slow_stream, send)
    assert _start_status(sent) == 408


@pytest.mark.asyncio
async def test_response_started_then_over_limit_does_not_fabricate_second_response() -> None:
    downstream = _EarlyResponseApp()
    app = BodyLimitMiddleware(downstream, settings=_settings())
    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    with pytest.raises(BodyLimitExceeded):
        await app(
            _scope(),
            _receive_from(_request_messages(b"x" * 20)),
            send,
        )
    starts = [message for message in sent if message["type"] == "http.response.start"]
    assert len(starts) == 1
    assert starts[0]["status"] == 200


@pytest.mark.asyncio
async def test_get_without_body_is_passed_through_untouched() -> None:
    downstream = _SpyApp()
    app = BodyLimitMiddleware(downstream, settings=_settings())
    sent = await _call(app, scope=_scope(method="GET", path="/api/v1/tasks"))
    assert _start_status(sent) == 200
    assert downstream.called is True


@pytest.mark.asyncio
async def test_http2_413_has_no_connection_header() -> None:
    downstream = _SpyApp()
    app = BodyLimitMiddleware(downstream, settings=_settings())
    sent = await _call(
        app,
        messages=[],
        scope=_scope(headers=[("content-length", "11")], http_version="2"),
    )
    assert _start_status(sent) == 413
    assert "connection" not in _header_map(sent)


@pytest.mark.asyncio
async def test_unknown_route_uses_default_limit() -> None:
    downstream = _SpyApp()
    app = BodyLimitMiddleware(downstream, settings=_settings())
    sent = await _call(
        app,
        messages=[],
        scope=_scope(path="/api/v1/unknown", headers=[("content-length", "11")]),
    )
    assert _start_status(sent) == 413
    assert downstream.called is False


@pytest.mark.asyncio
async def test_task_trailing_slash_uses_task_limit() -> None:
    downstream = _SpyApp()
    app = BodyLimitMiddleware(downstream, settings=_settings())
    sent = await _call(
        app,
        messages=[],
        scope=_scope(path="/api/v1/tasks/", headers=[("content-length", "11")]),
    )
    assert _start_status(sent) == 413


@pytest.mark.asyncio
async def test_approval_decision_uses_approval_limit() -> None:
    downstream = _SpyApp()
    app = BodyLimitMiddleware(downstream, settings=_settings())
    path = "/api/v1/approvals/123e4567-e89b-12d3-a456-426614174000/approve"
    sent = await _call(
        app,
        messages=[],
        scope=_scope(path=path, headers=[("content-length", "11")]),
    )
    assert _start_status(sent) == 413


@pytest.mark.asyncio
async def test_auth_path_uses_auth_limit() -> None:
    downstream = _SpyApp()
    app = BodyLimitMiddleware(downstream, settings=_settings())
    sent = await _call(
        app,
        messages=[],
        scope=_scope(path="/api/v1/auth/login", headers=[("content-length", "11")]),
    )
    assert _start_status(sent) == 413


@pytest.mark.asyncio
async def test_disconnect_is_passed_through_without_timeout() -> None:
    class _DisconnectApp:
        def __init__(self) -> None:
            self.seen = False

        async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
            message = await receive()
            self.seen = message["type"] == "http.disconnect"
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b""})

    downstream = _DisconnectApp()
    app = BodyLimitMiddleware(downstream, settings=_settings())
    sent = await _call(app, messages=[{"type": "http.disconnect"}])
    assert _start_status(sent) == 200
    assert downstream.seen is True


def test_default_limits_are_frozen() -> None:
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None,
        environment="test",
        jwt_secret_key="test-secret-key-0123456789abcdef0123456789abcdef",
    )
    assert settings.body_limit_enabled is True
    assert settings.body_limit_auth_bytes == 16 * 1024
    assert settings.body_limit_default_bytes == 64 * 1024
    assert settings.body_limit_task_create_bytes == 1024 * 1024
    assert settings.body_limit_conversation_bytes == 8 * 1024
    assert settings.body_limit_approval_bytes == 8 * 1024
    assert settings.body_read_idle_timeout_seconds == 10.0
    assert settings.body_read_total_timeout_seconds == 60.0


def test_total_timeout_shorter_than_idle_is_rejected() -> None:
    with pytest.raises(ValidationError):
        _settings(
            body_read_idle_timeout_seconds=10.0,
            body_read_total_timeout_seconds=5.0,
        )


@pytest.mark.parametrize(
    ("path", "root_path", "expected"),
    [
        ("/api/v1/tasks", "", "/api/v1/tasks"),
        ("/prefix/api/v1/tasks", "/prefix", "/api/v1/tasks"),
        ("/a/b/api/v1/tasks", "/a/b", "/api/v1/tasks"),
        ("/prefix", "/prefix", ""),
        ("/prefix-other/api/v1/tasks", "/prefix", "/prefix-other/api/v1/tasks"),
        ("/api/v1/tasks", "/prefix", "/api/v1/tasks"),
        ("/prefix/api/v1/tasks/", "/prefix", "/api/v1/tasks/"),
    ],
)
def test_route_path_matches_starlette_root_path_semantics(
    path: str, root_path: str, expected: str
) -> None:
    assert _route_path({"path": path, "root_path": root_path}) == expected


def test_root_path_uses_the_same_endpoint_limits_as_the_router() -> None:
    settings = _settings(
        body_limit_auth_bytes=11,
        body_limit_default_bytes=22,
        body_limit_task_create_bytes=33,
        body_limit_conversation_bytes=44,
        body_limit_approval_bytes=55,
    )
    approval = "/api/v1/approvals/123e4567-e89b-12d3-a456-426614174000/approve"
    cases = [
        ("/api/v1/auth/login", 11),
        ("/api/v1/tasks", 33),
        ("/api/v1/conversations", 44),
        (approval, 55),
        ("/api/v1/unknown", 22),
    ]
    for path, expected in cases:
        route_path = _route_path({"path": f"/prefix{path}", "root_path": "/prefix"})
        assert _resolve_limit(settings, "POST", route_path) == expected


@pytest.mark.asyncio
async def test_get_with_content_length_zero_releases_timeout_after_empty_body() -> None:
    class _SseLikeApp:
        def __init__(self) -> None:
            self.disconnect_seen = False

        async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [(b"content-type", b"text/event-stream")],
                }
            )
            first = await receive()
            assert first["type"] == "http.request"
            # This represents an SSE client-disconnect listener after the empty
            # body completed. It must use the raw receive without a timeout.
            second = await receive()
            self.disconnect_seen = second["type"] == "http.disconnect"
            await send({"type": "http.response.body", "body": b""})

    calls = 0

    async def receive() -> Message:
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"type": "http.request", "body": b"", "more_body": False}
        await asyncio.sleep(0.05)
        return {"type": "http.disconnect"}

    downstream = _SseLikeApp()
    app = BodyLimitMiddleware(
        downstream,
        settings=_settings(
            body_read_idle_timeout_seconds=0.01,
            body_read_total_timeout_seconds=0.01,
        ),
    )
    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    await app(
        _scope(method="GET", path="/api/v1/runs/1/stream", headers=[("content-length", "0")]),
        receive,
        send,
    )
    assert _start_status(sent) == 200
    assert downstream.disconnect_seen is True
