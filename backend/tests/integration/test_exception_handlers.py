"""Exception-handler compatibility tests (Batch 03-B-A1-R-FIX)."""

from __future__ import annotations

import json

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.types import Message, Scope

from app.core.exceptions import NotFoundError
from app.main import create_app
from tests.conftest import make_settings


def _scope(method: str, path: str, body: bytes = b"") -> Scope:
    headers = [(b"host", b"testserver"), (b"origin", b"http://allowed.test")]
    if body:
        headers.append((b"content-length", str(len(body)).encode()))
        headers.append((b"content-type", b"application/json"))
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "client": ("127.0.0.1", 1),
        "server": ("testserver", 80),
    }


async def _call(
    app: object, method: str, path: str, body: bytes = b"", *, swallow: bool = False
) -> list[Message]:
    sent: list[Message] = []
    messages = [{"type": "http.request", "body": body, "more_body": False}]

    async def receive() -> Message:
        if messages:
            return messages.pop(0)
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        sent.append(message)

    try:
        await app(_scope(method, path, body), receive, send)  # type: ignore[operator]
    except Exception:
        if not swallow:
            raise
    return sent


def _start(sent: list[Message]) -> dict[str, object]:
    return next(message for message in sent if message["type"] == "http.response.start")


def _body(sent: list[Message]) -> bytes:
    return b"".join(
        message.get("body", b"") for message in sent if message["type"] == "http.response.body"
    )


def _app() -> object:
    app = create_app(
        make_settings(
            "postgresql+asyncpg://unused/unused",
            cors_origins="http://allowed.test",
        )
    )

    @app.get("/__test__/recursion")
    async def business_recursion() -> None:
        raise RecursionError("business recursion")

    @app.get("/__test__/unicode")
    async def business_unicode() -> None:
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad byte")

    @app.post("/__test__/business")
    async def business(request: Request) -> JSONResponse:
        return JSONResponse({"ok": True})

    @app.get("/__test__/not-found")
    async def business_not_found() -> None:
        raise NotFoundError("missing")

    return app


async def test_deep_json_is_a_controlled_400() -> None:
    body = b"[" * 5000 + b"]" * 5000
    sent = await _call(_app(), "POST", "/api/v1/tasks", body)
    assert _start(sent)["status"] == 400
    assert json.loads(_body(sent))["code"] == 40001


async def test_invalid_utf8_json_is_a_controlled_400() -> None:
    sent = await _call(_app(), "POST", "/api/v1/tasks", b'{"objective":"\xff"}')
    assert _start(sent)["status"] == 400
    assert json.loads(_body(sent))["code"] == 40001


async def test_business_recursion_error_stays_a_server_error() -> None:
    # ServerErrorMiddleware sends the 500 response and then re-raises so the
    # server can log it; simulate that server-side behavior here.
    sent = await _call(_app(), "GET", "/__test__/recursion", swallow=True)
    assert _start(sent)["status"] == 500
    assert json.loads(_body(sent))["code"] == 50001


async def test_business_unicode_error_stays_a_server_error() -> None:
    sent = await _call(_app(), "GET", "/__test__/unicode", swallow=True)
    assert _start(sent)["status"] == 500
    assert json.loads(_body(sent))["code"] == 50001


async def test_404_shape_and_cors_are_preserved() -> None:
    sent = await _call(_app(), "GET", "/missing")
    start = _start(sent)
    assert start["status"] == 404
    assert json.loads(_body(sent)) == {"detail": "Not Found"}
    headers = {
        name.decode().lower(): value.decode()
        for name, value in start["headers"]  # type: ignore[union-attr]
    }
    assert headers["access-control-allow-origin"] == "http://allowed.test"


async def test_405_allow_header_and_cors_are_preserved() -> None:
    sent = await _call(_app(), "PUT", "/__test__/business")
    start = _start(sent)
    assert start["status"] == 405
    headers = {
        name.decode().lower(): value.decode()
        for name, value in start["headers"]  # type: ignore[union-attr]
    }
    assert headers["allow"] == "POST"
    assert headers["access-control-allow-origin"] == "http://allowed.test"


async def test_existing_business_error_envelope_is_preserved() -> None:
    sent = await _call(_app(), "GET", "/__test__/not-found")
    assert _start(sent)["status"] == 404
    assert json.loads(_body(sent))["code"] == 40401
