"""Rate-limit policies and route classification (Batch 03-B-A2).

Policies are mutually exclusive per layer: a dedicated user policy replaces the
ordinary authenticated-API policy instead of consuming both. IP and user layers
can both apply because they protect different subjects.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum

from starlette.types import Scope

from app.core.config import Settings


class Algorithm(str, Enum):
    FIXED = "fixed"
    SLIDING = "sliding"


class Dimension(str, Enum):
    IP = "ip"
    USER = "user"


@dataclass(frozen=True)
class Policy:
    name: str
    dimension: Dimension
    limit: int
    window_seconds: int
    algorithm: Algorithm
    fail_open: bool


@dataclass(frozen=True)
class PolicyRegistry:
    auth_login: Policy
    auth_register: Policy
    auth_refresh: Policy
    ip_default: Policy
    user_default: Policy
    task_create: Policy
    conversation_create: Policy
    approval_decision: Policy
    password_change: Policy
    run_query: Policy
    sse_connect: Policy
    by_name: Mapping[str, Policy]

    def get(self, name: str) -> Policy:
        return self.by_name[name]


def build_policy_registry(settings: Settings) -> PolicyRegistry:
    minute = 60
    policies = {
        "auth_login": Policy(
            name="auth_login",
            dimension=Dimension.IP,
            limit=settings.rate_limit_login_per_minute,
            window_seconds=minute,
            algorithm=Algorithm.FIXED,
            fail_open=False,
        ),
        "auth_register": Policy(
            name="auth_register",
            dimension=Dimension.IP,
            limit=settings.rate_limit_register_per_minute,
            window_seconds=minute,
            algorithm=Algorithm.FIXED,
            fail_open=False,
        ),
        "auth_refresh": Policy(
            name="auth_refresh",
            dimension=Dimension.IP,
            limit=settings.rate_limit_refresh_per_minute,
            window_seconds=minute,
            algorithm=Algorithm.FIXED,
            fail_open=False,
        ),
        "ip_default": Policy(
            name="ip_default",
            dimension=Dimension.IP,
            limit=settings.rate_limit_ip_default_per_minute,
            window_seconds=minute,
            algorithm=Algorithm.FIXED,
            fail_open=True,
        ),
        "user_default": Policy(
            name="user_default",
            dimension=Dimension.USER,
            limit=settings.rate_limit_user_default_per_minute,
            window_seconds=minute,
            algorithm=Algorithm.SLIDING,
            fail_open=True,
        ),
        "task_create": Policy(
            name="task_create",
            dimension=Dimension.USER,
            limit=settings.rate_limit_task_create_per_minute,
            window_seconds=minute,
            algorithm=Algorithm.SLIDING,
            fail_open=False,
        ),
        "conversation_create": Policy(
            name="conversation_create",
            dimension=Dimension.USER,
            limit=settings.rate_limit_conversation_create_per_minute,
            window_seconds=minute,
            algorithm=Algorithm.SLIDING,
            fail_open=False,
        ),
        "approval_decision": Policy(
            name="approval_decision",
            dimension=Dimension.USER,
            limit=settings.rate_limit_approval_decision_per_minute,
            window_seconds=minute,
            algorithm=Algorithm.SLIDING,
            fail_open=False,
        ),
        "password_change": Policy(
            name="password_change",
            dimension=Dimension.USER,
            limit=settings.rate_limit_password_change_per_minute,
            window_seconds=minute,
            algorithm=Algorithm.SLIDING,
            fail_open=False,
        ),
        "run_query": Policy(
            name="run_query",
            dimension=Dimension.USER,
            limit=settings.rate_limit_run_query_per_minute,
            window_seconds=minute,
            algorithm=Algorithm.SLIDING,
            fail_open=True,
        ),
        "sse_connect": Policy(
            name="sse_connect",
            dimension=Dimension.USER,
            limit=settings.rate_limit_sse_connect_per_minute,
            window_seconds=minute,
            algorithm=Algorithm.FIXED,
            fail_open=True,
        ),
    }
    return PolicyRegistry(
        auth_login=policies["auth_login"],
        auth_register=policies["auth_register"],
        auth_refresh=policies["auth_refresh"],
        ip_default=policies["ip_default"],
        user_default=policies["user_default"],
        task_create=policies["task_create"],
        conversation_create=policies["conversation_create"],
        approval_decision=policies["approval_decision"],
        password_change=policies["password_change"],
        run_query=policies["run_query"],
        sse_connect=policies["sse_connect"],
        by_name=policies,
    )


_AUTH_LOGIN = frozenset({"/api/v1/auth/login"})
_AUTH_REGISTER = frozenset({"/api/v1/auth/register"})
_AUTH_REFRESH = frozenset({"/api/v1/auth/refresh", "/api/v1/auth/logout"})
_TASK_CREATE = frozenset({"/api/v1/tasks"})
_CONVERSATION_CREATE = frozenset({"/api/v1/conversations"})
_AUTH_PASSWORD = frozenset({"/api/v1/auth/password"})
_API_PREFIX = "/api/v1/"


def route_path(scope: Scope) -> str:
    """Mirror Starlette's root_path handling for limit-policy decisions."""
    path = str(scope.get("path", ""))
    root_path = str(scope.get("root_path", "") or "")
    if not root_path or not path.startswith(root_path):
        return path
    if path == root_path:
        return ""
    if path[len(root_path)] == "/":
        return path[len(root_path) :]
    return path


def _normalized(path: str) -> str:
    return path.rstrip("/") or "/"


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


def _is_approval_decision(path: str) -> bool:
    parts = path.strip("/").split("/")
    return (
        len(parts) == 5
        and parts[0] == "api"
        and parts[1] == "v1"
        and parts[2] == "approvals"
        and _is_uuid(parts[3])
        and parts[4] in {"approve", "reject"}
    )


def _is_sse_connect(method: str, path: str) -> bool:
    if method != "GET":
        return False
    parts = path.strip("/").split("/")
    return (
        len(parts) == 5
        and parts[0] == "api"
        and parts[1] == "v1"
        and parts[2] == "runs"
        and _is_uuid(parts[3])
        and parts[4] == "stream"
    )


def _is_run_query(method: str, path: str) -> bool:
    if method != "GET":
        return False
    parts = path.strip("/").split("/")
    if len(parts) < 4 or parts[0] != "api" or parts[1] != "v1":
        return False
    if parts[2] == "tasks":
        return len(parts) == 5 and _is_uuid(parts[3]) and parts[4] == "runs"
    if parts[2] == "runs":
        return _is_uuid(parts[3])
    return False


def resolve_ip_policy(method: str, path: str, policies: PolicyRegistry) -> Policy:
    normalized = _normalized(path)
    if method == "POST":
        if normalized in _AUTH_LOGIN:
            return policies.auth_login
        if normalized in _AUTH_REGISTER:
            return policies.auth_register
        if normalized in _AUTH_REFRESH:
            return policies.auth_refresh
    return policies.ip_default


def resolve_user_policy(method: str, path: str, policies: PolicyRegistry) -> Policy:
    normalized = _normalized(path)
    if method == "POST":
        if normalized in _TASK_CREATE:
            return policies.task_create
        if normalized in _CONVERSATION_CREATE:
            return policies.conversation_create
        if normalized in _AUTH_PASSWORD:
            return policies.password_change
        if _is_approval_decision(normalized):
            return policies.approval_decision
    if _is_sse_connect(method, normalized):
        return policies.sse_connect
    if _is_run_query(method, normalized):
        return policies.run_query
    return policies.user_default


def should_apply_ip_limit(method: str, path: str) -> bool:
    """Health, non-API, and CORS preflight requests bypass Redis entirely."""
    if method == "OPTIONS":
        return False
    return _normalized(path).startswith(_API_PREFIX)


__all__ = [
    "Algorithm",
    "Dimension",
    "Policy",
    "PolicyRegistry",
    "build_policy_registry",
    "resolve_ip_policy",
    "resolve_user_policy",
    "route_path",
    "should_apply_ip_limit",
]
