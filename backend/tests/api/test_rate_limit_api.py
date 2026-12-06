"""Real FastAPI integration for IP/user rate-limit decisions (Batch 03-B-A2).

The Redis decision backend is replaced with a deterministic service so the
FastAPI middleware/dependency path can be exercised without a Redis server.
Real Redis Lua behavior is covered separately by the opt-in integration test.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import cast

import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import Settings
from app.main import create_app
from app.models.task import Task
from app.ratelimit.decision import RateLimitDecision, RateLimitUnavailable
from app.ratelimit.policies import Policy, build_policy_registry
from app.ratelimit.service import RateLimitService
from tests.conftest import make_settings

TASKS = "/api/v1/tasks"


class _StubRateLimitService:
    enabled = True

    def __init__(
        self,
        settings: Settings,
        *,
        reject: set[str] | None = None,
        fail_closed: set[str] | None = None,
        fail_open: set[str] | None = None,
    ) -> None:
        self.policies = build_policy_registry(settings)
        self.reject = reject or set()
        self.fail_closed = fail_closed or set()
        self.fail_open = fail_open or set()
        self.calls: list[tuple[str, str]] = []

    async def evaluate(self, policy: Policy, subject: str) -> RateLimitDecision:
        self.calls.append((policy.name, subject))
        if policy.name in self.fail_closed:
            raise RateLimitUnavailable("test outage")
        if policy.name in self.fail_open:
            return RateLimitDecision(
                allowed=True,
                limit=policy.limit,
                remaining=0,
                reset_at_ms=0,
                retry_after_ms=0,
                policy_name=policy.name,
                headers_enabled=False,
            )
        if policy.name in self.reject:
            return RateLimitDecision(
                allowed=False,
                limit=policy.limit,
                remaining=0,
                reset_at_ms=1_700_000_060_000,
                retry_after_ms=1_500,
                policy_name=policy.name,
            )
        return RateLimitDecision(
            allowed=True,
            limit=policy.limit,
            remaining=policy.limit - 1,
            reset_at_ms=1_700_000_060_000,
            retry_after_ms=0,
            policy_name=policy.name,
        )

    async def close(self) -> None:
        return None


def _as_service(stub: _StubRateLimitService) -> RateLimitService:
    return cast(RateLimitService, stub)


async def _replace_service(app: object, stub: _StubRateLimitService) -> None:
    state = app.state  # type: ignore[attr-defined]
    original = state.rate_limit
    state.rate_limit = _as_service(stub)
    await cast(RateLimitService, original).close()


@pytest_asyncio.fixture
async def rate_client(
    migrated_db: str,
    clean_db: None,
    checkpoint_ready: str,
) -> AsyncIterator[tuple[AsyncClient, _StubRateLimitService, object]]:
    settings = make_settings(migrated_db, rate_limit_enabled=True)
    stub = _StubRateLimitService(settings)
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        await _replace_service(app, stub)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client, stub, app


async def _auth(client: AsyncClient) -> dict[str, str]:
    email = f"ratelimit-{uuid.uuid4().hex[:8]}@example.com"
    register = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "Password123", "nickname": "u"},
    )
    assert register.status_code == 201
    login = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": "Password123"}
    )
    assert login.status_code == 200
    return {"Authorization": f"Bearer {login.json()['data']['access_token']}"}


async def _task_count(session_factory: async_sessionmaker) -> int:
    async with session_factory() as session:
        return int((await session.execute(select(func.count()).select_from(Task))).scalar_one())


async def _chunks(data: bytes, size: int = 64 * 1024):
    for start in range(0, len(data), size):
        yield data[start : start + size]


async def test_auth_ip_limit_rejects_before_body_parsing(
    migrated_db: str, clean_db: None, checkpoint_ready: str
) -> None:
    settings = make_settings(migrated_db, rate_limit_enabled=True)
    stub = _StubRateLimitService(settings, reject={"auth_login"})
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        await _replace_service(app, stub)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.post(
                "/api/v1/auth/login",
                content=b"this is not json",
                headers={
                    "Content-Type": "application/json",
                    "Origin": "http://localhost:5173",
                },
            )
    assert response.status_code == 429
    assert response.json()["code"] == 42901
    assert response.headers["retry-after"] == "2"
    assert response.headers["x-ratelimit-limit"] == "5"
    assert response.headers["x-ratelimit-remaining"] == "0"
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert "X-RateLimit-Limit" in response.headers["access-control-expose-headers"]


async def test_user_limit_rejects_task_create_without_writes(
    rate_client: tuple[AsyncClient, _StubRateLimitService, object],
    session_factory: async_sessionmaker,
) -> None:
    client, stub, _app = rate_client
    headers = await _auth(client)
    stub.reject.add("task_create")
    response = await client.post(
        TASKS,
        json={"objective": "should not be written"},
        headers=headers,
    )
    assert response.status_code == 429
    assert response.json()["code"] == 42901
    assert response.headers["retry-after"] == "2"
    assert response.headers["x-ratelimit-limit"] == "10"
    assert await _task_count(session_factory) == 0


async def test_fail_closed_returns_503_not_429(
    rate_client: tuple[AsyncClient, _StubRateLimitService, object],
    session_factory: async_sessionmaker,
) -> None:
    client, stub, _app = rate_client
    headers = await _auth(client)
    stub.fail_closed.add("task_create")
    response = await client.post(TASKS, json={"objective": "no write"}, headers=headers)
    assert response.status_code == 503
    assert response.json()["code"] == 50301
    assert "retry-after" not in response.headers
    assert await _task_count(session_factory) == 0


async def test_fail_open_allows_read_without_fake_quota_headers(
    rate_client: tuple[AsyncClient, _StubRateLimitService, object],
) -> None:
    client, stub, _app = rate_client
    headers = await _auth(client)
    stub.fail_open.add("user_default")
    response = await client.get("/api/v1/tasks", headers=headers)
    assert response.status_code == 200
    assert "x-ratelimit-limit" not in response.headers
    assert "x-ratelimit-remaining" not in response.headers


async def test_successful_user_request_exposes_user_policy_headers(
    rate_client: tuple[AsyncClient, _StubRateLimitService, object],
) -> None:
    client, _stub, _app = rate_client
    headers = await _auth(client)
    response = await client.get("/api/v1/tasks", headers=headers)
    assert response.status_code == 200
    assert response.headers["x-ratelimit-limit"] == "60"
    assert response.headers["x-ratelimit-remaining"] == "59"


async def test_dedicated_task_policy_replaces_default_policy(
    rate_client: tuple[AsyncClient, _StubRateLimitService, object],
) -> None:
    client, _stub, _app = rate_client
    headers = await _auth(client)
    response = await client.post(TASKS, json={"objective": "ok"}, headers=headers)
    assert response.status_code == 201
    assert response.headers["x-ratelimit-limit"] == "10"


async def test_disabled_rate_limit_does_not_emit_headers(
    client: AsyncClient,
) -> None:
    headers = await _auth(client)
    response = await client.get("/api/v1/tasks", headers=headers)
    assert response.status_code == 200
    assert "x-ratelimit-limit" not in response.headers


async def test_auth_ip_fail_closed_returns_503(
    migrated_db: str, clean_db: None, checkpoint_ready: str
) -> None:
    settings = make_settings(migrated_db, rate_limit_enabled=True)
    stub = _StubRateLimitService(settings, fail_closed={"auth_login"})
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        await _replace_service(app, stub)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.post(
                "/api/v1/auth/login",
                content=b"not json",
                headers={"Content-Type": "application/json"},
            )
    assert response.status_code == 503
    assert response.json()["code"] == 50301


async def test_cors_preflight_and_health_skip_rate_limit(
    rate_client: tuple[AsyncClient, _StubRateLimitService, object],
) -> None:
    client, stub, _app = rate_client
    preflight = await client.options(
        "/api/v1/tasks",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Authorization, Content-Type",
        },
    )
    assert preflight.status_code == 200
    health = await client.get("/health/live")
    assert health.status_code == 200
    assert stub.calls == []


async def test_sse_connect_policy_is_applied_after_auth(
    rate_client: tuple[AsyncClient, _StubRateLimitService, object],
) -> None:
    client, stub, _app = rate_client
    headers = await _auth(client)
    stub.reject.add("sse_connect")
    response = await client.get(
        f"/api/v1/runs/{uuid.uuid4()}/stream",
        headers=headers,
    )
    assert response.status_code == 429
    assert response.json()["code"] == 42901
    assert response.headers["x-ratelimit-limit"] == "10"


async def test_run_query_uses_its_dedicated_120_policy(
    rate_client: tuple[AsyncClient, _StubRateLimitService, object],
) -> None:
    client, _stub, _app = rate_client
    headers = await _auth(client)
    response = await client.get(f"/api/v1/runs/{uuid.uuid4()}", headers=headers)
    assert response.status_code == 404
    assert response.headers["x-ratelimit-limit"] == "120"


async def test_a1_chunked_body_limit_still_returns_413(
    rate_client: tuple[AsyncClient, _StubRateLimitService, object],
    session_factory: async_sessionmaker,
) -> None:
    client, _stub, _app = rate_client
    headers = await _auth(client)
    response = await client.post(
        TASKS,
        content=_chunks(b"x" * (1024 * 1024 + 1)),
        headers={**headers, "Content-Type": "application/json"},
    )
    assert response.status_code == 413
    assert response.json()["code"] == 41301
    assert await _task_count(session_factory) == 0


def _policies(stub: _StubRateLimitService) -> list[str]:
    return [name for name, _subject in stub.calls]


async def test_register_uses_its_own_ip_policy_before_body(
    migrated_db: str, clean_db: None, checkpoint_ready: str
) -> None:
    settings = make_settings(migrated_db, rate_limit_enabled=True)
    stub = _StubRateLimitService(settings, reject={"auth_register"})
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        await _replace_service(app, stub)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.post(
                "/api/v1/auth/register",
                content=b"not json at all",
                headers={"Content-Type": "application/json", "X-Forwarded-For": "198.51.100.9"},
            )
    assert response.status_code == 429
    assert response.headers["x-ratelimit-limit"] == "5"
    assert _policies(stub) == ["auth_register"]


async def test_refresh_uses_its_own_ip_policy(
    migrated_db: str, clean_db: None, checkpoint_ready: str
) -> None:
    settings = make_settings(migrated_db, rate_limit_enabled=True)
    stub = _StubRateLimitService(settings, reject={"auth_refresh"})
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        await _replace_service(app, stub)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.post(
                "/api/v1/auth/refresh",
                json={"refresh_token": "dummy-token"},
            )
    assert response.status_code == 429
    assert response.headers["x-ratelimit-limit"] == "30"
    assert _policies(stub) == ["auth_refresh"]


async def test_conversation_create_uses_dedicated_user_policy(
    rate_client: tuple[AsyncClient, _StubRateLimitService, object],
) -> None:
    client, stub, _app = rate_client
    headers = await _auth(client)
    stub.calls.clear()
    response = await client.post(
        "/api/v1/conversations",
        json={"title": "rate-limited conversation"},
        headers=headers,
    )
    assert response.status_code == 201
    assert response.headers["x-ratelimit-limit"] == "10"
    assert _policies(stub) == ["ip_default", "conversation_create"]


async def test_approval_decision_uses_dedicated_user_policy(
    rate_client: tuple[AsyncClient, _StubRateLimitService, object],
) -> None:
    client, stub, _app = rate_client
    headers = await _auth(client)
    stub.calls.clear()
    response = await client.post(
        f"/api/v1/approvals/{uuid.uuid4()}/approve",
        json={},
        headers=headers,
    )
    # The approval does not exist; the point is which policy was consumed.
    assert response.status_code == 404
    assert response.headers["x-ratelimit-limit"] == "30"
    assert _policies(stub) == ["ip_default", "approval_decision"]


async def test_task_cancel_uses_default_policy_and_fails_open(
    rate_client: tuple[AsyncClient, _StubRateLimitService, object],
) -> None:
    client, stub, _app = rate_client
    headers = await _auth(client)
    stub.calls.clear()
    stub.reject.add("user_default")
    rejected = await client.post(
        f"/api/v1/tasks/{uuid.uuid4()}/cancel",
        headers=headers,
    )
    assert rejected.status_code == 429
    assert rejected.headers["x-ratelimit-limit"] == "60"
    assert _policies(stub) == ["ip_default", "user_default"]

    stub.reject.clear()
    stub.fail_open.add("user_default")
    stub.calls.clear()
    failed_open = await client.post(
        f"/api/v1/tasks/{uuid.uuid4()}/cancel",
        headers=headers,
    )
    # Fail-open must not fabricate a 429; the endpoint still performs its own checks.
    assert failed_open.status_code == 404
    assert "x-ratelimit-limit" not in failed_open.headers
    assert _policies(stub) == ["ip_default", "user_default"]


async def test_logout_uses_refresh_ip_policy_without_user_policy(
    rate_client: tuple[AsyncClient, _StubRateLimitService, object],
) -> None:
    client, stub, _app = rate_client
    stub.calls.clear()
    response = await client.post(
        "/api/v1/auth/logout",
        json={"refresh_token": "dummy-token"},
    )
    assert response.status_code == 200
    assert _policies(stub) == ["auth_refresh"]

    # Rate-limit failures are real even though the token does not exist.
    stub.reject.add("auth_refresh")
    stub.calls.clear()
    rejected = await client.post(
        "/api/v1/auth/logout",
        json={"refresh_token": "dummy-token"},
    )
    assert rejected.status_code == 429
    assert rejected.json()["code"] == 42901

    stub.reject.clear()
    stub.fail_closed.add("auth_refresh")
    stub.calls.clear()
    unavailable = await client.post(
        "/api/v1/auth/logout",
        json={"refresh_token": "dummy-token"},
    )
    assert unavailable.status_code == 503
    assert unavailable.json()["code"] == 50301


async def test_password_change_is_fail_closed_under_user_policy(
    rate_client: tuple[AsyncClient, _StubRateLimitService, object],
) -> None:
    client, stub, _app = rate_client
    headers = await _auth(client)
    stub.fail_closed.add("password_change")
    stub.calls.clear()
    response = await client.post(
        "/api/v1/auth/password",
        json={"old_password": "Password123", "new_password": "NewPassword456"},
        headers=headers,
    )
    assert response.status_code == 503
    assert response.json()["code"] == 50301
    assert _policies(stub) == ["ip_default", "password_change"]


async def test_invalid_jwt_is_ip_limited_without_user_policy(
    rate_client: tuple[AsyncClient, _StubRateLimitService, object],
) -> None:
    client, stub, _app = rate_client
    stub.calls.clear()
    response = await client.get(
        "/api/v1/tasks",
        headers={"Authorization": "Bearer not-a-real-token"},
    )
    assert response.status_code == 401
    assert _policies(stub) == ["ip_default"]


async def test_forwarded_for_header_does_not_change_ip_identity(
    rate_client: tuple[AsyncClient, _StubRateLimitService, object],
) -> None:
    client, stub, _app = rate_client
    stub.calls.clear()
    for forwarded in ("203.0.113.7", "198.51.100.42"):
        response = await client.get(
            "/api/v1/tasks",
            headers={
                "Authorization": "Bearer not-a-real-token",
                "X-Forwarded-For": forwarded,
            },
        )
        assert response.status_code == 401
    subjects = {subject for name, subject in stub.calls if name == "ip_default"}
    assert len(subjects) == 1
