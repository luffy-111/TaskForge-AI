"""Uvicorn HTTP/1.1 framing tests for BodyLimitMiddleware (Batch 03-B-A1).

These tests exercise the real Uvicorn HTTP parser and protocol layer. They are
deliberately separate from the ASGI application tests: a request rejected by
Uvicorn before it reaches the application is not required to carry the
application JSON error envelope.
"""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import AsyncIterator

import pytest
import uvicorn
from starlette.types import Receive, Scope, Send

from app.core.body_limit import BodyLimitMiddleware
from app.core.config import Settings

LIMIT = 10


class _ReadAllApp:
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        chunks: list[bytes] = []
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                break
            if message["type"] == "http.request":
                chunks.append(message.get("body", b""))
                if not message.get("more_body", False):
                    break
        body = b"".join(chunks)
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/plain")],
            }
        )
        await send({"type": "http.response.body", "body": str(len(body)).encode()})


def _settings() -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        environment="test",
        jwt_secret_key="test-secret-key-0123456789abcdef0123456789abcdef",
        body_limit_enabled=True,
        body_limit_auth_bytes=LIMIT,
        body_limit_default_bytes=LIMIT,
        body_limit_task_create_bytes=LIMIT,
        body_limit_conversation_bytes=LIMIT,
        body_limit_approval_bytes=LIMIT,
        body_read_idle_timeout_seconds=5.0,
        body_read_total_timeout_seconds=10.0,
    )


@pytest.fixture
async def uvicorn_server() -> AsyncIterator[tuple[uvicorn.Server, int]]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    sock.setblocking(False)
    port = int(sock.getsockname()[1])

    app = BodyLimitMiddleware(_ReadAllApp(), settings=_settings())
    config = uvicorn.Config(
        app=app,
        log_level="warning",
        lifespan="off",
        access_log=False,
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve(sockets=[sock]))

    for _ in range(500):
        if server.started:
            break
        if task.done():
            task.result()
            raise AssertionError("uvicorn did not start")
        await asyncio.sleep(0.01)
    else:
        server.should_exit = True
        await task
        raise AssertionError("uvicorn startup timed out")

    try:
        yield server, port
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, timeout=10)
        sock.close()


async def _exchange(port: int, request: bytes) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(request)
        await writer.drain()
        return await asyncio.wait_for(reader.read(), timeout=5)
    finally:
        writer.close()
        await writer.wait_closed()


def _status_line(response: bytes) -> bytes:
    return response.split(b"\r\n", 1)[0]


def _headers(response: bytes) -> dict[str, str]:
    head = response.split(b"\r\n\r\n", 1)[0]
    parsed: dict[str, str] = {}
    for line in head.split(b"\r\n")[1:]:
        name, _, value = line.partition(b":")
        parsed[name.decode("latin-1").lower()] = value.strip().decode("latin-1")
    return parsed


def _body(response: bytes) -> bytes:
    return response.split(b"\r\n\r\n", 1)[1]


def _decoded_body(response: bytes) -> bytes:
    body = _body(response)
    if _headers(response).get("transfer-encoding", "").lower() != "chunked":
        return body
    decoded = b""
    rest = body
    while rest:
        line, rest = rest.split(b"\r\n", 1)
        size = int(line, 16)
        if size == 0:
            break
        decoded += rest[:size]
        rest = rest[size + 2 :]
    return decoded


async def test_content_length_fast_reject_returns_413_and_closes(
    uvicorn_server: tuple[uvicorn.Server, int],
) -> None:
    _, port = uvicorn_server
    response = await _exchange(
        port,
        (
            b"POST /api/v1/tasks HTTP/1.1\r\n"
            b"Host: 127.0.0.1\r\n"
            b"Content-Type: application/json\r\n"
            b"Content-Length: 11\r\n"
            b"\r\n"
        ),
    )
    assert _status_line(response).startswith(b"HTTP/1.1 413")
    headers = _headers(response)
    assert headers["connection"].lower() == "close"
    assert json.loads(_body(response))["code"] == 41301


async def test_chunked_over_limit_returns_413_and_closes(
    uvicorn_server: tuple[uvicorn.Server, int],
) -> None:
    _, port = uvicorn_server
    response = await _exchange(
        port,
        (
            b"POST /api/v1/tasks HTTP/1.1\r\n"
            b"Host: 127.0.0.1\r\n"
            b"Content-Type: application/json\r\n"
            b"Transfer-Encoding: chunked\r\n"
            b"Connection: close\r\n"
            b"\r\n"
            b"6\r\n123456\r\n"
            b"6\r\n123456\r\n"
            b"0\r\n\r\n"
        ),
    )
    assert _status_line(response).startswith(b"HTTP/1.1 413")
    assert json.loads(_body(response))["code"] == 41301


async def test_chunked_under_limit_is_accepted(
    uvicorn_server: tuple[uvicorn.Server, int],
) -> None:
    _, port = uvicorn_server
    response = await _exchange(
        port,
        (
            b"POST /api/v1/tasks HTTP/1.1\r\n"
            b"Host: 127.0.0.1\r\n"
            b"Content-Type: application/json\r\n"
            b"Transfer-Encoding: chunked\r\n"
            b"Connection: close\r\n"
            b"\r\n"
            b"3\r\n123\r\n"
            b"3\r\n456\r\n"
            b"0\r\n\r\n"
        ),
    )
    assert _status_line(response).startswith(b"HTTP/1.1 200")
    assert _decoded_body(response) == b"6"
