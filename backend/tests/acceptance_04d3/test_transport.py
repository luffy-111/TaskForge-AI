"""Transport boundary tests: unregistered, single-use, redirect and local HTTP."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
from scripts.acceptance_04d3.context import AttemptContext, current_attempt
from scripts.acceptance_04d3.ledger import AcceptanceLedger
from scripts.acceptance_04d3.policy import (
    AcceptanceBudgetRejected,
    AcceptanceTransportError,
)
from scripts.acceptance_04d3.transport import AuditedTransport
from tests.acceptance_04d3.support import MODEL, make_policy, success_payload


def _reserve(ledger: AcceptanceLedger):
    return ledger.reserve(
        task_id="task-1",
        run_id="run-1",
        purpose="planner",
        request_fingerprint="f" * 64,
        input_reserve=10,
        output_reserve=10,
    )


def _context(ledger: AcceptanceLedger, url: str):
    reservation = _reserve(ledger)
    return AttemptContext(
        ledger=ledger,
        reservation=reservation,
        allowed_model=MODEL,
        allowed_url=url,
        allowed_path="/chat/completions",
    )


@pytest.mark.asyncio
async def test_unregistered_transport_request_is_rejected(tmp_path: Path) -> None:
    ledger = AcceptanceLedger.initialize(tmp_path / "ledger.sqlite", make_policy())
    transport = AuditedTransport(
        httpx.MockTransport(lambda _request: httpx.Response(200, json=success_payload())),
        ledger=ledger,
    )
    try:
        with pytest.raises(AcceptanceTransportError, match="no reservation"):
            await transport.handle_async_request(
                httpx.Request("POST", "https://example.invalid/chat/completions")
            )
        assert ledger.metrics().reserved_attempts == 0
        assert ledger.metrics().blocked_attempts == 1
    finally:
        await transport.aclose()
        ledger.close()


@pytest.mark.asyncio
async def test_same_reservation_cannot_send_twice(tmp_path: Path) -> None:
    ledger = AcceptanceLedger.initialize(tmp_path / "ledger.sqlite", make_policy())
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=success_payload())

    transport = AuditedTransport(httpx.MockTransport(handler), ledger=ledger)
    context = _context(ledger, "https://example.invalid/chat/completions")
    token = current_attempt.set(context)
    request = httpx.Request(
        "POST",
        "https://example.invalid/chat/completions",
        json={"model": MODEL, "messages": []},
    )
    try:
        response = await transport.handle_async_request(request)
        assert response.status_code == 200
        with pytest.raises(AcceptanceBudgetRejected, match="not reusable"):
            await transport.handle_async_request(request)
        assert calls == 1
        assert transport.transport_attempts == 1
    finally:
        current_attempt.reset(token)
        await transport.aclose()
        ledger.close()


@pytest.mark.asyncio
async def test_url_mismatch_is_rejected_and_stops_batch(tmp_path: Path) -> None:
    ledger = AcceptanceLedger.initialize(tmp_path / "ledger.sqlite", make_policy())
    transport = AuditedTransport(
        httpx.MockTransport(lambda _request: httpx.Response(200, json=success_payload())),
        ledger=ledger,
    )
    context = _context(ledger, "https://example.invalid/chat/completions")
    token = current_attempt.set(context)
    try:
        with pytest.raises(AcceptanceTransportError, match="target"):
            await transport.handle_async_request(
                httpx.Request(
                    "POST",
                    "https://evil.invalid/chat/completions",
                    json={"model": MODEL, "messages": []},
                )
            )
        assert ledger.metrics().batch_status == "stopped"
        assert transport.transport_attempts == 0
    finally:
        current_attempt.reset(token)
        await transport.aclose()
        ledger.close()


@pytest.mark.asyncio
async def test_redirect_is_not_followed(tmp_path: Path) -> None:
    ledger = AcceptanceLedger.initialize(tmp_path / "ledger.sqlite", make_policy())
    transport = AuditedTransport(
        httpx.MockTransport(
            lambda _request: httpx.Response(302, headers={"location": "https://evil.invalid"})
        ),
        ledger=ledger,
    )
    url = "https://example.invalid/chat/completions"
    context = _context(ledger, url)
    token = current_attempt.set(context)
    try:
        with pytest.raises(AcceptanceTransportError, match="redirect"):
            await transport.handle_async_request(
                httpx.Request("POST", url, json={"model": MODEL, "messages": []})
            )
        assert ledger.metrics().batch_status == "stopped"
        assert transport.transport_attempts == 1
    finally:
        current_attempt.reset(token)
        await transport.aclose()
        ledger.close()


class _LocalHandler(BaseHTTPRequestHandler):
    calls = 0

    def do_POST(self) -> None:  # noqa: N802 - stdlib handler name
        type(self).calls += 1
        length = int(self.headers.get("content-length", "0"))
        body = self.rfile.read(length)
        payload = json.loads(body)
        assert payload["model"] == MODEL
        response = json.dumps(success_payload()).encode("utf-8")
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, _format: str, *_args: object) -> None:
        return None


@pytest.fixture
def local_server() -> Iterator[tuple[str, int]]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _LocalHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", server.server_port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.asyncio
async def test_local_http_service_counts_real_socket_send(
    tmp_path: Path, local_server: tuple[str, int]
) -> None:
    base, _port = local_server
    ledger = AcceptanceLedger.initialize(tmp_path / "ledger.sqlite", make_policy())
    audited = AuditedTransport(httpx.AsyncHTTPTransport(), ledger=ledger)
    client = httpx.AsyncClient(
        transport=audited, trust_env=False, follow_redirects=False, timeout=5.0
    )
    url = base + "/chat/completions"
    context = _context(ledger, url)
    token = current_attempt.set(context)
    try:
        response = await client.post(
            url, json={"model": MODEL, "messages": [{"role": "user", "content": "hi"}]}
        )
        assert response.status_code == 200
        assert audited.transport_attempts == 1
        assert _LocalHandler.calls == 1
        result = ledger.confirm(
            context.reservation.attempt_id,
            prompt_tokens=11,
            completion_tokens=7,
            total_tokens=18,
            usage_reported=True,
        )
        assert result.status == "confirmed"
    finally:
        current_attempt.reset(token)
        await client.aclose()
        ledger.close()
