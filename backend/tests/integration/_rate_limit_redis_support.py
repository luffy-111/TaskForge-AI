"""Shared helpers for opt-in real Redis rate-limit integration tests.

Every test uses a unique key prefix and only deletes keys under that prefix.
The fixture refuses non-loopback addresses and the shared default ports.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from urllib.parse import urlparse

import pytest
from redis import asyncio as aioredis

from app.core.config import Settings
from app.ratelimit.policies import Algorithm, Dimension, Policy

JWT_SECRET = "redis-test-secret-0123456789abcdef0123456789"


def _redis_env_error() -> str | None:
    raw = os.getenv("TASKFORGE_TEST_REDIS_URL", "").strip()
    allowed = os.getenv("TASKFORGE_TEST_REDIS_ALLOW", "").strip() == "1"
    if not raw or not allowed:
        return "real Redis integration requires TASKFORGE_TEST_REDIS_URL and ALLOW=1"
    parsed = urlparse(raw)
    if parsed.scheme not in {"redis", "rediss"}:
        return "unsupported test Redis scheme"
    host = parsed.hostname or ""
    if host not in {"127.0.0.1", "localhost", "::1"}:
        return "real Redis integration only permits loopback test instances"
    if parsed.port in {6379, 6383}:
        return "refusing default/shared Redis ports; use a dedicated test port"
    return None


def redis_test_available() -> bool:
    """Used by module-level skipif so missing Redis skips each test exactly once."""
    return _redis_env_error() is None


def resolve_redis_url() -> str:
    error = _redis_env_error()
    if error is not None:
        pytest.skip(error)
    return os.environ["TASKFORGE_TEST_REDIS_URL"].strip()


def unique_prefix() -> str:
    return f"tf:rltest:{uuid.uuid4().hex}"


def redis_settings(url: str, prefix: str, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "environment": "test",
        "jwt_secret_key": JWT_SECRET,
        "rate_limit_enabled": True,
        "redis_url": url,
        "rate_limit_key_prefix": prefix,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


def make_policy(
    name: str,
    *,
    limit: int,
    window_seconds: int,
    algorithm: Algorithm = Algorithm.FIXED,
    dimension: Dimension = Dimension.IP,
    fail_open: bool = True,
) -> Policy:
    return Policy(
        name=name,
        dimension=dimension,
        limit=limit,
        window_seconds=window_seconds,
        algorithm=algorithm,
        fail_open=fail_open,
    )


async def cleanup_prefix(url: str, prefix: str) -> None:
    """Delete only keys created under this test's unique prefix."""
    client = aioredis.from_url(url, decode_responses=True)
    try:
        keys = [key async for key in client.scan_iter(match=f"{prefix}:*")]
        if keys:
            await client.delete(*keys)
    finally:
        await client.aclose()


async def redis_now_ms(url: str | None = None) -> int:
    client = aioredis.from_url(url or resolve_redis_url(), decode_responses=True)
    try:
        seconds, microseconds = await client.time()
        return int(seconds) * 1000 + int(microseconds) // 1000
    finally:
        await client.aclose()


async def wait_for_fresh_window(window_seconds: int, *, max_fraction: float = 0.2) -> None:
    """Wait until the current window is young, so short tests cannot cross a boundary."""
    url = resolve_redis_url()
    window_ms = window_seconds * 1000
    while True:
        into = (await redis_now_ms(url)) % window_ms
        if into <= window_ms * max_fraction:
            return
        await asyncio.sleep((window_ms - into) / 1000 + 0.01)


async def wait_for_late_window(window_seconds: int, *, min_fraction: float = 0.75) -> None:
    """Wait until the current window is late, for fixed-window boundary-burst tests."""
    url = resolve_redis_url()
    window_ms = window_seconds * 1000
    while True:
        into = (await redis_now_ms(url)) % window_ms
        if into >= window_ms * min_fraction:
            return
        await asyncio.sleep((window_ms * min_fraction - into) / 1000 + 0.01)


async def sleep_past_window_boundary(window_seconds: int, *, margin: float = 0.05) -> None:
    url = resolve_redis_url()
    window_ms = window_seconds * 1000
    into = (await redis_now_ms(url)) % window_ms
    await asyncio.sleep((window_ms - into) / 1000 + margin)


__all__ = [
    "JWT_SECRET",
    "cleanup_prefix",
    "redis_now_ms",
    "redis_settings",
    "redis_test_available",
    "sleep_past_window_boundary",
    "make_policy",
    "resolve_redis_url",
    "unique_prefix",
    "wait_for_fresh_window",
    "wait_for_late_window",
]
