"""Policy registry and route classification tests (Batch 03-B-A2)."""

from __future__ import annotations

import uuid

import pytest

from app.core.config import Settings
from app.ratelimit.policies import (
    Algorithm,
    Dimension,
    build_policy_registry,
    resolve_ip_policy,
    resolve_user_policy,
    route_path,
    should_apply_ip_limit,
)

APPROVAL_ID = str(uuid.uuid4())
RUN_ID = str(uuid.uuid4())
TASK_ID = str(uuid.uuid4())


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "_env_file": None,
        "environment": "test",
        "jwt_secret_key": "policy-test-secret-0123456789abcdef0123456789",
        "rate_limit_enabled": True,
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def test_frozen_policy_limits_and_algorithms() -> None:
    policies = build_policy_registry(_settings())
    assert policies.auth_login.limit == 5
    assert policies.auth_register.limit == 5
    assert policies.auth_refresh.limit == 30
    assert policies.ip_default.limit == 300
    assert policies.user_default.limit == 60
    assert policies.task_create.limit == 10
    assert policies.conversation_create.limit == 10
    assert policies.approval_decision.limit == 30
    assert policies.password_change.limit == 5
    assert policies.run_query.limit == 120
    assert policies.sse_connect.limit == 10
    assert policies.auth_login.algorithm is Algorithm.FIXED
    assert policies.ip_default.algorithm is Algorithm.FIXED
    assert policies.user_default.algorithm is Algorithm.SLIDING
    assert policies.task_create.algorithm is Algorithm.SLIDING
    assert policies.sse_connect.algorithm is Algorithm.FIXED
    assert policies.user_default.dimension is Dimension.USER
    assert policies.ip_default.dimension is Dimension.IP
    assert policies.auth_login.fail_open is False
    assert policies.ip_default.fail_open is True
    assert policies.user_default.fail_open is True
    assert policies.task_create.fail_open is False
    assert policies.conversation_create.fail_open is False
    assert policies.approval_decision.fail_open is False
    assert policies.password_change.fail_open is False
    assert policies.run_query.fail_open is True
    assert policies.sse_connect.fail_open is True


def test_configurable_limits_are_used() -> None:
    policies = build_policy_registry(
        _settings(
            rate_limit_login_per_minute=1,
            rate_limit_task_create_per_minute=2,
            rate_limit_run_query_per_minute=3,
        )
    )
    assert policies.auth_login.limit == 1
    assert policies.task_create.limit == 2
    assert policies.run_query.limit == 3


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/api/v1/auth/login", "auth_login"),
        ("/api/v1/auth/login/", "auth_login"),
        ("/api/v1/auth/register", "auth_register"),
        ("/api/v1/auth/refresh", "auth_refresh"),
        ("/api/v1/auth/logout", "auth_refresh"),
        ("/api/v1/tasks", "ip_default"),
        ("/api/v1/unknown", "ip_default"),
    ],
)
def test_ip_policy_resolution(path: str, expected: str) -> None:
    policies = build_policy_registry(_settings())
    assert resolve_ip_policy("POST", path, policies).name == expected


@pytest.mark.parametrize(
    ("method", "path", "expected"),
    [
        ("POST", "/api/v1/tasks", "task_create"),
        ("POST", "/api/v1/tasks/", "task_create"),
        ("POST", "/api/v1/conversations", "conversation_create"),
        ("POST", "/api/v1/auth/password", "password_change"),
        ("POST", f"/api/v1/approvals/{APPROVAL_ID}/approve", "approval_decision"),
        ("POST", f"/api/v1/approvals/{APPROVAL_ID}/reject", "approval_decision"),
        ("GET", f"/api/v1/runs/{RUN_ID}/stream", "sse_connect"),
        ("GET", f"/api/v1/tasks/{TASK_ID}/runs", "run_query"),
        ("GET", f"/api/v1/runs/{RUN_ID}", "run_query"),
        ("GET", f"/api/v1/runs/{RUN_ID}/steps", "run_query"),
        ("GET", f"/api/v1/runs/{RUN_ID}/tool-calls", "run_query"),
        ("GET", f"/api/v1/runs/{RUN_ID}/tool-results", "run_query"),
        ("GET", "/api/v1/tasks", "user_default"),
        ("GET", "/api/v1/conversations", "user_default"),
        ("GET", "/api/v1/approvals", "user_default"),
        ("POST", f"/api/v1/tasks/{TASK_ID}/cancel", "user_default"),
        ("POST", "/api/v1/auth/logout", "user_default"),
        ("GET", "/api/v1/unknown", "user_default"),
        ("POST", "/api/v1/approvals/not-a-uuid/approve", "user_default"),
        ("GET", "/api/v1/runs/not-a-uuid", "user_default"),
    ],
)
def test_user_policy_resolution(method: str, path: str, expected: str) -> None:
    policies = build_policy_registry(_settings())
    assert resolve_user_policy(method, path, policies).name == expected


def test_ip_layer_skips_health_and_options() -> None:
    assert should_apply_ip_limit("GET", "/health/live") is False
    assert should_apply_ip_limit("GET", "/health/ready") is False
    assert should_apply_ip_limit("OPTIONS", "/api/v1/tasks") is False
    assert should_apply_ip_limit("GET", "/api/v1/tasks") is True


@pytest.mark.parametrize(
    ("path", "root", "expected"),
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
def test_route_path_root_semantics(path: str, root: str, expected: str) -> None:
    assert route_path({"path": path, "root_path": root}) == expected
