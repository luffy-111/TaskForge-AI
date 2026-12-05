"""RateLimitService and Lua-backend lifecycle tests (Batch 03-B-A2)."""

from __future__ import annotations

import asyncio

import pytest
from redis.exceptions import NoScriptError

from app.core.config import Settings
from app.ratelimit.backend import (
    _FIXED_WINDOW_LUA,
    _SLIDING_WINDOW_LUA,
    RedisRateLimitBackend,
)
from app.ratelimit.decision import (
    RateLimitDecision,
    RateLimitUnavailable,
)
from app.ratelimit.headers import rate_limit_headers, retry_after_seconds
from app.ratelimit.policies import Policy, build_policy_registry
from app.ratelimit.service import RateLimitService


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "_env_file": None,
        "environment": "test",
        "jwt_secret_key": "service-test-secret-0123456789abcdef0123456789",
        "rate_limit_enabled": True,
        "rate_limit_redis_io_timeout_seconds": 0.02,
        "rate_limit_circuit_failure_threshold": 2,
        "rate_limit_circuit_open_seconds": 0.02,
        "rate_limit_failure_log_interval_seconds": 0.01,
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def _decision(policy: Policy, allowed: bool = True) -> RateLimitDecision:
    return RateLimitDecision(
        allowed=allowed,
        limit=policy.limit,
        remaining=policy.limit - 1 if allowed else 0,
        reset_at_ms=1_000_000,
        retry_after_ms=0 if allowed else 1_000,
        policy_name=policy.name,
    )


class _Backend:
    def __init__(self, *, error: Exception | None = None, allowed: bool = True) -> None:
        self.error = error
        self.allowed = allowed
        self.calls = 0
        self.closed = False

    async def evaluate(self, policy: Policy, subject: str) -> RateLimitDecision:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return _decision(policy, self.allowed)

    async def close(self) -> None:
        self.closed = True


async def test_allowed_and_rejected_decisions_are_returned() -> None:
    settings = _settings()
    policies = build_policy_registry(settings)
    backend = _Backend()
    service = RateLimitService(settings, backend=backend)

    allowed = await service.evaluate(policies.user_default, "user")
    assert allowed.allowed is True
    assert service.rejection_count == 0

    backend.allowed = False
    rejected = await service.evaluate(policies.user_default, "user")
    assert rejected.allowed is False
    assert service.rejection_count == 1


async def test_fail_open_policy_degrades_without_headers() -> None:
    settings = _settings()
    policies = build_policy_registry(settings)
    service = RateLimitService(settings, backend=_Backend(error=ConnectionError("down")))

    decision = await service.evaluate(policies.user_default, "user")
    assert decision.allowed is True
    assert decision.headers_enabled is False
    assert service.degraded_count == 1


async def test_fail_closed_policy_raises_unavailable() -> None:
    settings = _settings()
    policies = build_policy_registry(settings)
    service = RateLimitService(settings, backend=_Backend(error=ConnectionError("down")))

    with pytest.raises(RateLimitUnavailable):
        await service.evaluate(policies.task_create, "user")


async def test_timeout_is_treated_as_backend_failure() -> None:
    class _SlowBackend:
        async def evaluate(self, policy: Policy, subject: str) -> RateLimitDecision:
            await asyncio.sleep(1)
            return _decision(policy)

        async def close(self) -> None:
            return None

    settings = _settings(rate_limit_redis_io_timeout_seconds=0.005)
    policies = build_policy_registry(settings)
    service = RateLimitService(settings, backend=_SlowBackend())
    decision = await service.evaluate(policies.user_default, "user")
    assert decision.allowed is True
    assert decision.headers_enabled is False


async def test_circuit_opens_and_half_open_recovers() -> None:
    settings = _settings()
    policies = build_policy_registry(settings)
    backend = _Backend(error=ConnectionError("down"))
    service = RateLimitService(settings, backend=backend)

    await service.evaluate(policies.user_default, "user")
    await service.evaluate(policies.user_default, "user")
    assert service._circuit.state == "open"  # noqa: SLF001
    calls_before = backend.calls
    await service.evaluate(policies.user_default, "user")
    assert backend.calls == calls_before

    await asyncio.sleep(0.03)
    backend.error = None
    recovered = await service.evaluate(policies.user_default, "user")
    assert recovered.allowed is True
    assert service._circuit.state == "closed"  # noqa: SLF001


async def test_cancellation_propagates() -> None:
    settings = _settings()
    policies = build_policy_registry(settings)
    service = RateLimitService(settings, backend=_Backend(error=asyncio.CancelledError()))

    with pytest.raises(asyncio.CancelledError):
        await service.evaluate(policies.user_default, "user")


async def test_disabled_service_does_not_use_backend() -> None:
    settings = _settings(rate_limit_enabled=False)
    policies = build_policy_registry(settings)
    backend = _Backend()
    service = RateLimitService(settings, backend=backend)

    decision = await service.evaluate(policies.task_create, "user")
    assert decision.allowed is True
    assert decision.headers_enabled is False
    assert backend.calls == 0


class _FakeRedis:
    def __init__(self, *, fail_evalsha_once: bool = False) -> None:
        self.fail_evalsha_once = fail_evalsha_once
        self.loaded: list[str] = []
        self.evalsha_calls: list[tuple[object, ...]] = []

    async def script_load(self, script: str) -> bytes:
        self.loaded.append(script)
        return b"sha-1"

    async def evalsha(self, *args: object) -> list[int]:
        self.evalsha_calls.append(args)
        if self.fail_evalsha_once:
            self.fail_evalsha_once = False
            raise NoScriptError("missing")
        return [1, 10, 9, 60_000, 0]


def _backend_with_fake(settings: Settings, fake: _FakeRedis) -> RedisRateLimitBackend:
    backend = object.__new__(RedisRateLimitBackend)
    backend._timeout = 0.1  # noqa: SLF001
    backend._prefix = settings.rate_limit_key_prefix  # noqa: SLF001
    backend._environment = settings.environment  # noqa: SLF001
    backend._client = fake  # noqa: SLF001
    backend._fixed_sha = None  # noqa: SLF001
    backend._sliding_sha = None  # noqa: SLF001
    return backend


async def test_noscript_reloads_once_then_runs() -> None:
    settings = _settings()
    policies = build_policy_registry(settings)
    fake = _FakeRedis(fail_evalsha_once=True)
    backend = _backend_with_fake(settings, fake)

    decision = await backend.evaluate(policies.auth_login, "127.0.0.1")
    assert decision.allowed is True
    assert len(fake.evalsha_calls) == 2
    assert len(fake.loaded) == 2  # initial load + NOSCRIPT reload


async def test_script_load_and_evalsha_success() -> None:
    settings = _settings()
    policies = build_policy_registry(settings)
    fake = _FakeRedis()
    backend = _backend_with_fake(settings, fake)

    decision = await backend.evaluate(policies.user_default, "user")
    assert decision.allowed is True
    assert decision.limit == 10
    assert decision.remaining == 9
    assert decision.reset_at_ms == 60_000
    assert len(fake.evalsha_calls) == 1
    assert len(fake.loaded) == 1


def test_sliding_script_reads_previous_window_from_same_key_family() -> None:
    """Regression: previous-window key must be the previous ':cur:' key."""
    assert "':cur:' .. (window - 1)" in _SLIDING_WINDOW_LUA
    assert ":prev:" not in _SLIDING_WINDOW_LUA


def test_window_ttls_cover_the_full_participation_period() -> None:
    # Fixed keys only live for their own window + grace.
    assert "PEXPIREAT" in _FIXED_WINDOW_LUA
    assert "(window + 1) * window_ms + grace_ms" in _FIXED_WINDOW_LUA
    # Sliding keys are read as previous during the whole next window.
    assert "PEXPIREAT" in _SLIDING_WINDOW_LUA
    assert "(window + 2) * window_ms + grace_ms" in _SLIDING_WINDOW_LUA
    assert "(window + 1) * window_ms + grace_ms" in _SLIDING_WINDOW_LUA


def test_rate_limit_headers_use_real_decision_values() -> None:
    allowed = RateLimitDecision(
        allowed=True,
        limit=60,
        remaining=59,
        reset_at_ms=1_700_000_060_000,
        retry_after_ms=0,
        policy_name="user_default",
    )
    assert rate_limit_headers(allowed) == {
        "X-RateLimit-Limit": "60",
        "X-RateLimit-Remaining": "59",
        "X-RateLimit-Reset": "1700000060",
    }
    assert "Retry-After" not in rate_limit_headers(allowed, include_retry_after=True)

    rejected = RateLimitDecision(
        allowed=False,
        limit=10,
        remaining=0,
        reset_at_ms=1_700_000_060_000,
        retry_after_ms=1_001,
        policy_name="task_create",
    )
    assert rate_limit_headers(rejected, include_retry_after=True)["Retry-After"] == "2"
    assert retry_after_seconds(rejected) == 2


def test_degraded_decision_never_emits_fake_quota_headers() -> None:
    degraded = RateLimitDecision(
        allowed=True,
        limit=60,
        remaining=0,
        reset_at_ms=0,
        retry_after_ms=0,
        policy_name="user_default",
        headers_enabled=False,
    )
    assert rate_limit_headers(degraded) == {}
