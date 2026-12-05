"""Circuit generation, ticket and cancellation tests (Batch 03-B-A2-R-FIX)."""

from __future__ import annotations

import asyncio

import pytest
from redis import exceptions as redis_exceptions

from app.core.config import Settings
from app.ratelimit.decision import (
    RateLimitDecision,
    RateLimitProtocolError,
    RateLimitUnavailable,
)
from app.ratelimit.policies import Policy, build_policy_registry
from app.ratelimit.service import RateLimitService


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "_env_file": None,
        "environment": "test",
        "jwt_secret_key": "circuit-test-secret-0123456789abcdef0123456789",
        "rate_limit_enabled": True,
        "rate_limit_redis_io_timeout_seconds": 0.02,
        "rate_limit_circuit_failure_threshold": 1,
        "rate_limit_circuit_open_seconds": 0.05,
        "rate_limit_failure_log_interval_seconds": 999,
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def _decision(policy: Policy) -> RateLimitDecision:
    return RateLimitDecision(
        allowed=True,
        limit=policy.limit,
        remaining=policy.limit - 1,
        reset_at_ms=1_000_000,
        retry_after_ms=0,
        policy_name=policy.name,
    )


class _ControlledBackend:
    """Deterministic async backend used to construct circuit races."""

    def __init__(self) -> None:
        self.mode = "ok"
        self.calls = 0
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def evaluate(self, policy: Policy, subject: str) -> RateLimitDecision:
        self.calls += 1
        self.entered.set()
        mode = self.mode
        if mode == "block":
            await self.release.wait()
        elif mode == "block_fail":
            await self.release.wait()
            raise redis_exceptions.ConnectionError("probe outage")
        elif mode == "fail":
            raise redis_exceptions.ConnectionError("probe outage")
        elif mode == "timeout":
            raise TimeoutError("probe timeout")
        elif mode == "protocol":
            raise RateLimitProtocolError("probe protocol")
        elif mode == "response":
            raise redis_exceptions.ResponseError("probe lua error")
        elif mode == "bug":
            raise AttributeError("probe bug")
        return _decision(policy)

    async def close(self) -> None:
        return None


def _service(
    backend: _ControlledBackend, **overrides: object
) -> tuple[RateLimitService, Policy, Policy]:
    settings = _settings(**overrides)
    policies = build_policy_registry(settings)
    return RateLimitService(settings, backend=backend), policies.user_default, policies.task_create


async def _start_blocked(
    service: RateLimitService,
    backend: _ControlledBackend,
    policy: Policy,
    subject: str,
    *,
    fail_after_block: bool = False,
) -> asyncio.Task[RateLimitDecision]:
    backend.mode = "block_fail" if fail_after_block else "block"
    backend.entered.clear()
    task = asyncio.create_task(service.evaluate(policy, subject))
    await backend.entered.wait()
    return task


async def test_closed_cancellation_propagates_without_state_change() -> None:
    backend = _ControlledBackend()
    service, policy, _ = _service(backend)
    task = await _start_blocked(service, backend, policy, "user")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert service._circuit.state == "closed"  # noqa: SLF001
    assert service._circuit.half_open_inflight == 0  # noqa: SLF001


async def test_half_open_cancellation_releases_probe_and_recovers() -> None:
    backend = _ControlledBackend()
    service, policy, _ = _service(backend)
    backend.mode = "fail"
    await service.evaluate(policy, "user")
    assert service._circuit.state == "open"  # noqa: SLF001

    await asyncio.sleep(0.12)
    task = await _start_blocked(service, backend, policy, "user")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert service._circuit.state == "open"  # noqa: SLF001
    assert service._circuit.half_open_inflight == 0  # noqa: SLF001

    await asyncio.sleep(0.12)
    backend.mode = "ok"
    recovered = await service.evaluate(policy, "user")
    assert recovered.allowed is True
    assert recovered.headers_enabled is True
    assert service._circuit.state == "closed"  # noqa: SLF001


async def test_old_generation_success_does_not_close_new_circuit() -> None:
    backend = _ControlledBackend()
    service, policy, _ = _service(backend, rate_limit_circuit_open_seconds=1.0)
    task = await _start_blocked(service, backend, policy, "slow")
    backend.mode = "fail"
    await service.evaluate(policy, "opens")
    generation = service._circuit.generation  # noqa: SLF001
    assert generation == 1

    backend.mode = "ok"
    backend.release.set()
    late = await task
    assert late.allowed is True
    assert service._circuit.state == "open"  # noqa: SLF001
    assert service._circuit.generation == generation  # noqa: SLF001


async def test_old_generation_failure_does_not_extend_new_circuit() -> None:
    backend = _ControlledBackend()
    service, policy, _ = _service(backend)
    task = await _start_blocked(service, backend, policy, "slow", fail_after_block=True)
    backend.mode = "fail"
    await service.evaluate(policy, "opens")
    generation = service._circuit.generation  # noqa: SLF001
    opened_at = service._circuit.opened_at  # noqa: SLF001

    backend.release.set()
    late = await task
    assert late.allowed is True
    assert late.headers_enabled is False
    assert service._circuit.state == "open"  # noqa: SLF001
    assert service._circuit.generation == generation  # noqa: SLF001
    assert service._circuit.opened_at == opened_at  # noqa: SLF001


async def test_half_open_success_ignores_old_failure() -> None:
    backend = _ControlledBackend()
    service, policy, _ = _service(backend)
    task = await _start_blocked(service, backend, policy, "slow", fail_after_block=True)
    backend.mode = "fail"
    await service.evaluate(policy, "opens")
    await asyncio.sleep(0.12)

    backend.mode = "ok"
    probe = await service.evaluate(policy, "probe")
    assert probe.allowed is True
    assert service._circuit.state == "closed"  # noqa: SLF001

    backend.mode = "fail"
    backend.release.set()
    late = await task
    assert late.allowed is True
    assert service._circuit.state == "closed"  # noqa: SLF001


async def test_half_open_failure_ignores_old_success() -> None:
    backend = _ControlledBackend()
    service, policy, fail_closed = _service(backend)
    task = await _start_blocked(service, backend, policy, "slow")
    backend.mode = "fail"
    await service.evaluate(policy, "opens")
    await asyncio.sleep(0.12)

    backend.mode = "fail"
    with pytest.raises(RateLimitUnavailable):
        await service.evaluate(fail_closed, "probe")
    generation = service._circuit.generation  # noqa: SLF001
    assert service._circuit.state == "open"  # noqa: SLF001

    backend.mode = "ok"
    backend.release.set()
    late = await task
    assert late.allowed is True
    assert service._circuit.state == "open"  # noqa: SLF001
    assert service._circuit.generation == generation  # noqa: SLF001


async def test_half_open_allows_only_one_backend_probe() -> None:
    backend = _ControlledBackend()
    service, policy, _ = _service(backend)
    backend.mode = "fail"
    await service.evaluate(policy, "opens")
    await asyncio.sleep(0.12)

    task = await _start_blocked(service, backend, policy, "probe")
    calls = backend.calls
    second = await service.evaluate(policy, "second")
    assert second.allowed is True
    assert second.headers_enabled is False
    assert backend.calls == calls

    backend.mode = "ok"
    backend.release.set()
    first = await task
    assert first.allowed is True
    assert service._circuit.state == "closed"  # noqa: SLF001


async def test_unexpected_programming_error_is_not_fail_open() -> None:
    backend = _ControlledBackend()
    service, policy, _ = _service(backend)
    backend.mode = "bug"
    with pytest.raises(AttributeError):
        await service.evaluate(policy, "user")
    assert service.failure_count == 0
    assert service.degraded_count == 0


async def test_unexpected_error_during_half_open_releases_probe_slot() -> None:
    backend = _ControlledBackend()
    service, policy, _ = _service(backend)
    backend.mode = "fail"
    await service.evaluate(policy, "user")
    await asyncio.sleep(0.12)

    backend.mode = "bug"
    with pytest.raises(AttributeError):
        await service.evaluate(policy, "user")
    assert service._circuit.state == "open"  # noqa: SLF001
    assert service._circuit.half_open_inflight == 0  # noqa: SLF001

    await asyncio.sleep(0.12)
    backend.mode = "ok"
    recovered = await service.evaluate(policy, "user")
    assert recovered.allowed is True
    assert service._circuit.state == "closed"  # noqa: SLF001


@pytest.mark.parametrize("mode", ["fail", "timeout", "protocol", "response"])
async def test_failures_degrade_by_policy_and_classify_protocol(mode: str) -> None:
    backend = _ControlledBackend()
    service, fail_open_policy, _ = _service(backend)
    backend.mode = mode
    decision = await service.evaluate(fail_open_policy, "user")
    assert decision.allowed is True
    assert decision.headers_enabled is False
    assert service.failure_count == 1
    assert service.protocol_error_count == (1 if mode in {"protocol", "response"} else 0)
    assert service._circuit.state == "open"  # noqa: SLF001

    backend2 = _ControlledBackend()
    service2, _, fail_closed = _service(backend2)
    backend2.mode = mode
    with pytest.raises(RateLimitUnavailable):
        await service2.evaluate(fail_closed, "user")


async def test_multiple_open_half_open_closed_cycles() -> None:
    backend = _ControlledBackend()
    service, policy, _ = _service(backend)
    for _ in range(3):
        backend.mode = "fail"
        decided = await service.evaluate(policy, "user")
        assert decided.headers_enabled is False
        assert service._circuit.state == "open"  # noqa: SLF001
        await asyncio.sleep(0.12)
        backend.mode = "ok"
        recovered = await service.evaluate(policy, "user")
        assert recovered.headers_enabled is True
        assert service._circuit.state == "closed"  # noqa: SLF001
        assert service._circuit.half_open_inflight == 0  # noqa: SLF001

    assert service._circuit.generation == 3  # noqa: SLF001
