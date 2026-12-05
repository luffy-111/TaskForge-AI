"""ASGI integration tests for request body protection (Batch 03-B-A1)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterable

from fastapi import Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.types import Message, Receive, Scope, Send

from app.core.body_limit import BodyLimitMiddleware
from app.main import create_app
from tests.conftest import make_settings

TASK_PATH = "/api/v1/tasks"


def _scope(
    *,
    method: str = "POST",
    path: str = TASK_PATH,
    headers: Iterable[tuple[str, str]] = (),
    http_version: str = "1.1",
    app: object | None = None,
) -> Scope:
    scope: Scope = {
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
    if app is not None:
        scope["app"] = app
    return scope


def _receive_from(messages: list[Message]) -> Receive:
    async def receive() -> Message:
        if messages:
            return messages.pop(0)
        return {"type": "http.disconnect"}

    return receive


def _start_status(sent: list[Message]) -> int:
    for message in sent:
        if message["type"] == "http.response.start":
            return int(message["status"])
    raise AssertionError("no response start message")


def _start_headers(sent: list[Message]) -> dict[str, str]:
    for message in sent:
        if message["type"] == "http.response.start":
            return {
                name.decode("latin-1").lower(): value.decode("latin-1")
                for name, value in message["headers"]
            }
    raise AssertionError("no response start message")


def _response_body(sent: list[Message]) -> bytes:
    return b"".join(
        message.get("body", b"") for message in sent if message["type"] == "http.response.body"
    )


async def _call_app(
    app: object,
    *,
    scope: Scope,
    messages: list[Message] | None = None,
) -> list[Message]:
    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    await app(scope, _receive_from(messages or []), send)  # type: ignore[operator]
    return sent


def _middleware_names(app: object) -> list[str]:
    stack = app.build_middleware_stack()  # type: ignore[attr-defined]
    names: list[str] = []
    current: object | None = stack
    while current is not None:
        names.append(type(current).__name__)
        current = getattr(current, "app", None)
    return names


def test_middleware_stack_order() -> None:
    app = create_app(
        make_settings("postgresql+asyncpg://unused/unused", cors_origins="http://allowed.test")
    )
    names = _middleware_names(app)
    assert names.index("ServerErrorMiddleware") < names.index("CORSMiddleware")
    assert names.index("CORSMiddleware") < names.index("BodyLimitMiddleware")
    assert names.index("BodyLimitMiddleware") < names.index("ExceptionMiddleware")


async def test_cors_headers_are_preserved_on_413() -> None:
    app = create_app(
        make_settings("postgresql+asyncpg://unused/unused", cors_origins="http://allowed.test")
    )
    scope = _scope(
        app=app,
        headers=[
            ("content-length", str(1024 * 1024 + 1)),
            ("origin", "http://allowed.test"),
        ],
    )
    sent = await _call_app(app, scope=scope)
    assert _start_status(sent) == 413
    assert _start_headers(sent)["access-control-allow-origin"] == "http://allowed.test"
    assert _start_headers(sent)["connection"] == "close"
    assert json.loads(_response_body(sent))["code"] == 41301


async def test_http2_413_has_no_illegal_connection_header() -> None:
    app = create_app(
        make_settings("postgresql+asyncpg://unused/unused", cors_origins="http://allowed.test")
    )
    scope = _scope(
        app=app,
        headers=[
            ("content-length", str(1024 * 1024 + 1)),
            ("origin", "http://allowed.test"),
        ],
        http_version="2",
    )
    sent = await _call_app(app, scope=scope)
    assert _start_status(sent) == 413
    assert "connection" not in _start_headers(sent)


async def test_malformed_framing_returns_400_envelope() -> None:
    app = create_app(
        make_settings("postgresql+asyncpg://unused/unused", cors_origins="http://allowed.test")
    )
    scope = _scope(
        app=app,
        headers=[
            ("content-length", "1"),
            ("content-length", "1"),
            ("origin", "http://allowed.test"),
        ],
    )
    sent = await _call_app(app, scope=scope)
    assert _start_status(sent) == 400
    assert json.loads(_response_body(sent))["code"] == 40001
    assert _start_headers(sent)["access-control-allow-origin"] == "http://allowed.test"


async def test_streaming_response_is_not_buffered_or_altered() -> None:
    chunks = [b"data: one\n\n", b"data: two\n\n", b"data: three\n\n"]

    class _StreamingApp:
        async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [(b"content-type", b"text/event-stream")],
                }
            )
            for chunk in chunks:
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
            await send({"type": "http.response.body", "body": b"", "more_body": False})

    settings = make_settings("postgresql+asyncpg://unused/unused")
    wrapped = BodyLimitMiddleware(_StreamingApp(), settings=settings)
    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    await wrapped(
        _scope(method="GET", path="/api/v1/runs/123/stream"),
        _receive_from([]),
        send,
    )
    assert _start_status(sent) == 200
    assert _response_body(sent) == b"".join(chunks)
    assert [
        message.get("more_body") for message in sent if message["type"] == "http.response.body"
    ] == [
        True,
        True,
        True,
        False,
    ]


def _real_app(**overrides: object) -> object:
    params: dict[str, object] = {
        "cors_origins": "http://allowed.test",
        "body_limit_default_bytes": 10,
        "body_limit_task_create_bytes": 10,
        "body_limit_conversation_bytes": 10,
        "body_limit_auth_bytes": 10,
        "body_limit_approval_bytes": 10,
        "body_read_idle_timeout_seconds": 5.0,
        "body_read_total_timeout_seconds": 10.0,
    }
    params.update(overrides)
    settings = make_settings("postgresql+asyncpg://unused/unused", **params)
    app = create_app(settings)

    @app.post("/__test__/echo")
    async def echo(request: Request) -> JSONResponse:
        body = await request.body()
        return JSONResponse({"length": len(body)})

    @app.get("/__test__/sse")
    async def sse() -> StreamingResponse:
        async def events():
            await asyncio.sleep(0.05)
            yield b"data: ok\n\n"

        return StreamingResponse(events(), media_type="text/event-stream")

    return app


def _chunked_scope(path: str = "/__test__/echo") -> Scope:
    return _scope(
        path=path,
        headers=[("transfer-encoding", "chunked"), ("origin", "http://allowed.test")],
    )


async def test_real_fastapi_chunked_body_at_limit_is_accepted() -> None:
    app = _real_app()
    sent = await _call_app(
        app,
        scope=_chunked_scope(),
        messages=[
            {"type": "http.request", "body": b"12345", "more_body": True},
            {"type": "http.request", "body": b"12345", "more_body": False},
        ],
    )
    assert _start_status(sent) == 200
    assert json.loads(_response_body(sent))["length"] == 10


async def test_real_fastapi_chunked_body_one_byte_over_limit_returns_413() -> None:
    app = _real_app()
    sent = await _call_app(
        app,
        scope=_chunked_scope(),
        messages=[
            {"type": "http.request", "body": b"12345", "more_body": True},
            {"type": "http.request", "body": b"123456", "more_body": False},
        ],
    )
    assert _start_status(sent) == 413
    assert json.loads(_response_body(sent))["code"] == 41301
    assert _start_headers(sent)["access-control-allow-origin"] == "http://allowed.test"
    assert _start_headers(sent)["connection"] == "close"


async def test_real_fastapi_content_length_over_limit_returns_413() -> None:
    app = _real_app()
    sent = await _call_app(
        app,
        scope=_scope(
            path="/api/v1/tasks",
            headers=[("content-length", "11"), ("origin", "http://allowed.test")],
        ),
    )
    assert _start_status(sent) == 413
    assert json.loads(_response_body(sent))["code"] == 41301


async def test_real_fastapi_idle_timeout_returns_408() -> None:
    app = _real_app(
        body_read_idle_timeout_seconds=0.01,
        body_read_total_timeout_seconds=0.05,
    )

    async def slow_receive() -> Message:
        await asyncio.sleep(0.2)
        return {"type": "http.request", "body": b"x", "more_body": False}

    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    await app(_chunked_scope(), slow_receive, send)  # type: ignore[operator]
    assert _start_status(sent) == 408
    assert json.loads(_response_body(sent))["code"] == 40001
    assert _start_headers(sent)["access-control-allow-origin"] == "http://allowed.test"
    assert _start_headers(sent)["connection"] == "close"


async def test_real_fastapi_total_timeout_returns_408() -> None:
    app = _real_app(
        body_read_idle_timeout_seconds=0.02,
        body_read_total_timeout_seconds=0.02,
    )

    async def slow_receive() -> Message:
        import asyncio

        await asyncio.sleep(0.05)
        return {"type": "http.request", "body": b"x", "more_body": True}

    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    await app(_chunked_scope(), slow_receive, send)  # type: ignore[operator]
    assert _start_status(sent) == 408
    assert json.loads(_response_body(sent))["code"] == 40001


async def test_real_fastapi_client_disconnect_is_not_a_timeout() -> None:
    app = _real_app(body_read_idle_timeout_seconds=0.01)

    async def disconnect_receive() -> Message:
        return {"type": "http.disconnect"}

    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    await app(_scope(path="/api/v1/tasks"), disconnect_receive, send)  # type: ignore[operator]
    assert _start_status(sent) == 400
    assert json.loads(_response_body(sent))["code"] == 40001


async def test_real_fastapi_http2_413_has_no_connection_header() -> None:
    app = _real_app()
    sent = await _call_app(
        app,
        scope=_scope(
            path="/__test__/echo",
            headers=[("transfer-encoding", "chunked")],
            http_version="2",
        ),
        messages=[
            {"type": "http.request", "body": b"12345", "more_body": True},
            {"type": "http.request", "body": b"123456", "more_body": False},
        ],
    )
    assert _start_status(sent) == 413
    assert "connection" not in _start_headers(sent)


async def test_real_fastapi_sse_with_content_length_zero_outlives_body_timeout() -> None:
    app = _real_app(
        body_read_idle_timeout_seconds=0.01,
        body_read_total_timeout_seconds=0.02,
    )
    reads = 0

    async def receive() -> Message:
        nonlocal reads
        reads += 1
        if reads == 1:
            return {"type": "http.request", "body": b"", "more_body": False}
        await asyncio.sleep(0.1)
        return {"type": "http.disconnect"}

    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    await app(
        _scope(
            method="GET",
            path="/__test__/sse",
            headers=[("content-length", "0")],
        ),
        receive,
        send,
    )  # type: ignore[operator]
    assert _start_status(sent) == 200
    assert b"data: ok" in _response_body(sent)
