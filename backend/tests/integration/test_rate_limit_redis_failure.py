"""Opt-in real-transport failure, circuit and recovery tests for A2 rate limiting.

These tests need TASKFORGE_TEST_REDIS_URL / ALLOW=1 because the recovery case
relays to the dedicated test Redis through a local TCP proxy. The proxy lets a
test simulate a network interruption without stopping or flushing the Redis
instance; the container itself is never touched.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
import pytest_asyncio

from app.ratelimit.backend import RateLimitBackend, RedisRateLimitBackend
from app.ratelimit.decision import RateLimitDecision, RateLimitUnavailable
from app.ratelimit.policies import Policy
from app.ratelimit.service import RateLimitService
from tests.integration._rate_limit_redis_support import (
    cleanup_prefix,
    make_policy,
    redis_settings,
    redis_test_available,
    resolve_redis_url,
    unique_prefix,
    wait_for_fresh_window,
)

pytestmark = pytest.mark.skipif(
    not redis_test_available(),
    reason="real Redis integration requires TASKFORGE_TEST_REDIS_URL and ALLOW=1",
)


@pytest_asyncio.fixture
async def prefix() -> AsyncIterator[str]:
    value = unique_prefix()
    try:
        yield value
    finally:
        await cleanup_prefix(resolve_redis_url(), value)


def _closed_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _redis_host_port(url: str) -> tuple[str, int]:
    from urllib.parse import urlparse

    parsed = urlparse(url)
    return parsed.hostname or "127.0.0.1", parsed.port or 6379


class _CountingBackend:
    """Counts attempts so circuit-open behavior can be asserted without clock tricks."""

    def __init__(self, inner: RateLimitBackend) -> None:
        self.inner = inner
        self.calls = 0

    async def evaluate(self, policy: Policy, subject: str) -> RateLimitDecision:
        self.calls += 1
        return await self.inner.evaluate(policy, subject)

    async def close(self) -> None:
        await self.inner.close()


class _GatedBackend:
    """Delegates to a real Redis backend but can hold a call deterministically."""

    def __init__(self, inner: RateLimitBackend) -> None:
        self.inner = inner
        self.gate: asyncio.Event | None = None
        self.entered = asyncio.Event()
        self.calls = 0

    async def evaluate(self, policy: Policy, subject: str) -> RateLimitDecision:
        self.calls += 1
        self.entered.set()
        if self.gate is not None:
            await self.gate.wait()
        return await self.inner.evaluate(policy, subject)

    async def close(self) -> None:
        await self.inner.close()


class _HangingServer:
    """Accepts TCP connections and never answers, producing a real socket timeout."""

    def __init__(self) -> None:
        self.port = 0
        self._server: asyncio.AbstractServer | None = None
        self._writers: set[asyncio.StreamWriter] = set()

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = int(self._server.sockets[0].getsockname()[1])

    async def _handle(self, _reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.add(writer)
        try:
            await asyncio.sleep(3600)
        finally:
            with contextlib.suppress(Exception):
                writer.close()
            self._writers.discard(writer)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        for writer in list(self._writers):
            with contextlib.suppress(Exception):
                writer.close()
        self._writers.clear()


class _TcpProxy:
    """Loopback relay to the dedicated test Redis; stopping it refuses connections."""

    def __init__(self, target_host: str, target_port: int) -> None:
        self._target = (target_host, target_port)
        self.port = 0
        self._server: asyncio.AbstractServer | None = None
        self._writers: set[asyncio.StreamWriter] = set()

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", self.port)
        self.port = int(self._server.sockets[0].getsockname()[1])

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            upstream_reader, upstream_writer = await asyncio.open_connection(*self._target)
        except OSError:
            writer.close()
            return
        self._writers.update({writer, upstream_writer})

        async def pump(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
            try:
                while data := await src.read(65536):
                    dst.write(data)
                    await dst.drain()
            except (ConnectionError, OSError, asyncio.CancelledError):
                pass
            finally:
                with contextlib.suppress(Exception):
                    dst.close()

        try:
            await asyncio.gather(pump(reader, upstream_writer), pump(upstream_reader, writer))
        finally:
            self._writers.discard(writer)
            self._writers.discard(upstream_writer)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        for writer in list(self._writers):
            with contextlib.suppress(Exception):
                writer.close()
        self._writers.clear()
        await asyncio.sleep(0.05)


def _service(
    settings: Any, policy: Policy | None = None
) -> tuple[RateLimitService, _CountingBackend]:
    backend = _CountingBackend(RedisRateLimitBackend(settings))
    service = RateLimitService(settings, backend=backend)
    return service, backend


async def _evaluate_until(
    service: RateLimitService,
    policy: Policy,
    subject: str,
    predicate: Callable[[RateLimitDecision], bool],
    *,
    attempts: int = 25,
    delay: float = 0.1,
) -> RateLimitDecision:
    last: RateLimitDecision | None = None
    for _ in range(attempts):
        last = await service.evaluate(policy, subject)
        if predicate(last):
            return last
        await asyncio.sleep(delay)
    assert last is not None
    return last


@pytest.mark.asyncio
async def test_closed_port_fail_open_and_fail_closed(prefix: str) -> None:
    url = f"redis://127.0.0.1:{_closed_port()}/0"
    settings = redis_settings(url, prefix, rate_limit_redis_io_timeout_seconds=0.1)
    open_service, _ = _service(settings)
    fail_closed_service, _ = _service(settings)
    try:
        open_policy = make_policy("it_fail_open", limit=10, window_seconds=60, fail_open=True)
        decision = await open_service.evaluate(open_policy, "subject")
        assert decision.allowed is True
        assert decision.headers_enabled is False
        assert open_service.failure_count == 1
        assert open_service.degraded_count == 1

        closed_policy = make_policy("it_fail_closed", limit=10, window_seconds=60, fail_open=False)
        with pytest.raises(RateLimitUnavailable):
            await fail_closed_service.evaluate(closed_policy, "subject")
    finally:
        await open_service.close()
        await fail_closed_service.close()


@pytest.mark.asyncio
async def test_real_command_timeout_is_bounded(prefix: str) -> None:
    server = _HangingServer()
    await server.start()
    settings = redis_settings(
        f"redis://127.0.0.1:{server.port}/0",
        prefix,
        rate_limit_redis_io_timeout_seconds=0.1,
    )
    service, _ = _service(settings)
    policy = make_policy("it_timeout", limit=10, window_seconds=60, fail_open=True)
    try:
        started = time.monotonic()
        decision = await service.evaluate(policy, "subject")
        elapsed = time.monotonic() - started
        assert decision.allowed is True
        assert decision.headers_enabled is False
        assert 0.05 <= elapsed < 1.5
        assert service.failure_count == 1
    finally:
        await service.close()
        await server.stop()


@pytest.mark.asyncio
async def test_circuit_opens_and_half_open_retries_real_backend(prefix: str) -> None:
    url = f"redis://127.0.0.1:{_closed_port()}/0"
    settings = redis_settings(
        url,
        prefix,
        rate_limit_redis_io_timeout_seconds=0.1,
        rate_limit_circuit_failure_threshold=2,
        rate_limit_circuit_open_seconds=0.2,
    )
    service, counting = _service(settings)
    policy = make_policy("it_circuit", limit=10, window_seconds=60, fail_open=True)
    try:
        first = await service.evaluate(policy, "subject")
        second = await service.evaluate(policy, "subject")
        assert first.allowed and second.allowed
        assert first.headers_enabled is False and second.headers_enabled is False
        assert counting.calls == 2

        # Circuit is open: further calls must not reach the backend at all.
        open_calls = counting.calls
        for _ in range(3):
            decision = await service.evaluate(policy, "subject")
            assert decision.allowed is True
            assert decision.headers_enabled is False
        assert counting.calls == open_calls

        # After the open interval exactly one half-open probe reaches the backend.
        await asyncio.sleep(0.25)
        await service.evaluate(policy, "subject")
        assert counting.calls == open_calls + 1
        # The probe failed, so the circuit reopened and the next call is local.
        again = await service.evaluate(policy, "subject")
        assert again.headers_enabled is False
        assert counting.calls == open_calls + 1
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_network_interruption_recovers_and_counting_continues(prefix: str) -> None:
    target_host, target_port = _redis_host_port(resolve_redis_url())
    proxy = _TcpProxy(target_host, target_port)
    await proxy.start()
    settings = redis_settings(
        f"redis://127.0.0.1:{proxy.port}/0",
        prefix,
        rate_limit_redis_io_timeout_seconds=0.1,
        rate_limit_circuit_failure_threshold=2,
        rate_limit_circuit_open_seconds=0.2,
    )
    service, counting = _service(settings)
    policy = make_policy("it_recovery", limit=5, window_seconds=60, fail_open=True)
    allowed = 0
    try:
        await wait_for_fresh_window(60, max_fraction=0.9)
        first = await service.evaluate(policy, "recovery-subject")
        assert first.allowed is True and first.headers_enabled is True
        allowed += 1

        await proxy.stop()
        outage_one = await service.evaluate(policy, "recovery-subject")
        outage_two = await service.evaluate(policy, "recovery-subject")
        assert outage_one.allowed is True and outage_one.headers_enabled is False
        assert outage_two.allowed is True and outage_two.headers_enabled is False
        assert service.failure_count >= 2

        # Circuit open: no backend attempts while the proxy is down.
        open_calls = counting.calls
        for _ in range(2):
            await service.evaluate(policy, "recovery-subject")
        assert counting.calls == open_calls

        await asyncio.sleep(0.25)
        await proxy.start()
        recovered = await _evaluate_until(
            service, policy, "recovery-subject", lambda decision: decision.headers_enabled
        )
        assert recovered.headers_enabled is True
        assert recovered.allowed is True
        allowed += 1

        while allowed < 5:
            decision = await service.evaluate(policy, "recovery-subject")
            assert decision.headers_enabled is True
            assert decision.allowed is True
            allowed += 1
        rejected = await service.evaluate(policy, "recovery-subject")
        assert rejected.allowed is False
        assert rejected.headers_enabled is True
        assert rejected.retry_after_ms >= 1
    finally:
        await service.close()
        await proxy.stop()


@pytest.mark.asyncio
async def test_cancelled_half_open_probe_recovers_with_real_redis(prefix: str) -> None:
    target_host, target_port = _redis_host_port(resolve_redis_url())
    proxy = _TcpProxy(target_host, target_port)
    await proxy.start()
    settings = redis_settings(
        f"redis://127.0.0.1:{proxy.port}/0",
        prefix,
        rate_limit_redis_io_timeout_seconds=0.1,
        rate_limit_circuit_failure_threshold=1,
        rate_limit_circuit_open_seconds=0.15,
        rate_limit_circuit_half_open_max_calls=1,
    )
    gated = _GatedBackend(RedisRateLimitBackend(settings))
    service = RateLimitService(settings, backend=gated)
    policy = make_policy("it_cancel_recovery", limit=20, window_seconds=60, fail_open=True)
    try:
        await wait_for_fresh_window(60, max_fraction=0.9)
        first = await service.evaluate(policy, "cancel-subject")
        assert first.allowed is True
        assert first.headers_enabled is True

        await proxy.stop()
        outage = await service.evaluate(policy, "cancel-subject")
        assert outage.allowed is True
        assert outage.headers_enabled is False
        assert service._circuit.state == "open"  # noqa: SLF001

        await asyncio.sleep(0.2)
        gated.gate = asyncio.Event()
        gated.entered.clear()
        probe = asyncio.create_task(service.evaluate(policy, "cancel-subject"))
        await gated.entered.wait()
        probe.cancel()
        with pytest.raises(asyncio.CancelledError):
            await probe
        assert service._circuit.state == "open"  # noqa: SLF001
        assert service._circuit.half_open_inflight == 0  # noqa: SLF001

        gated.gate = None
        await proxy.start()
        await asyncio.sleep(0.2)
        recovered = await _evaluate_until(
            service, policy, "cancel-subject", lambda decision: decision.headers_enabled
        )
        assert recovered.allowed is True
        assert recovered.headers_enabled is True
        assert recovered.remaining == first.remaining - 1
        assert service._circuit.state == "closed"  # noqa: SLF001

        continued = await service.evaluate(policy, "cancel-subject")
        assert continued.allowed is True
        assert continued.headers_enabled is True
        assert continued.remaining == first.remaining - 2
    finally:
        await service.close()
        await proxy.stop()
