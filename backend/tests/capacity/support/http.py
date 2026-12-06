"""HTTP, auth, database-observation and evidence helpers for Batch E-2 tests.

This module is test-only. It uses the real FastAPI app factory, the real
Authentication dependency and real PostgreSQL sessions. It never logs request
or response bodies, tokens, passwords or Authorization headers.
"""

from __future__ import annotations

import asyncio
import json
import platform
import subprocess
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import httpx
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.core.security import create_access_token
from app.main import create_app
from app.models.execution_run import ExecutionRun
from app.models.message import Message
from app.models.task import Task
from app.repositories.user import UserRepository
from app.services.conversation import ConversationService
from tests.capacity.support.db import CapacityRun
from tests.capacity.support.loadgen import (
    LoadRequest,
    RequestOutcome,
    RunSummary,
)
from tests.conftest import make_settings

REPO_ROOT = Path(__file__).resolve().parents[3]
EVIDENCE_ROOT = REPO_ROOT / "test-results" / "capacity"


def capacity_app_settings(run: CapacityRun, **overrides: object) -> Settings:
    """Build production-shaped app settings for one isolated capacity database."""
    database_url = run.database.engine.url.render_as_string(hide_password=False)
    base: dict[str, object] = {
        "database_url": database_url,
        "runtime_enabled": False,
        "recovery_enabled": False,
        "rate_limit_enabled": False,
        "max_user_pending_tasks": 10,
        "max_global_pending_tasks": 100,
        "max_concurrent_tasks": 5,
        "max_user_concurrent": 3,
        "task_admission_lock_timeout_seconds": 2.0,
        "task_admission_transaction_timeout_seconds": 8.0,
        "database_pool_size": 20,
        "database_max_overflow": 10,
        "database_pool_timeout_seconds": 3.0,
        "database_statement_timeout_seconds": 5.0,
        "database_lock_timeout_seconds": 2.0,
        "checkpoint_pool_min_size": 1,
        "checkpoint_pool_max_size": 4,
        "checkpoint_pool_timeout_seconds": 3.0,
        "dispatcher_interval_seconds": 0.02,
    }
    base.update(overrides)
    return make_settings(database_url, **base)


@asynccontextmanager
async def capacity_http_app(
    run: CapacityRun,
    **overrides: object,
) -> AsyncIterator[tuple[FastAPI, httpx.AsyncClient, Settings]]:
    """Start the real FastAPI lifespan and an ASGI HTTP client for one test."""
    settings = capacity_app_settings(run, **overrides)
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://capacity.test",
            timeout=30.0,
        ) as client:
            yield app, client, settings


@dataclass(frozen=True, slots=True)
class CapacityUser:
    user_id: uuid.UUID
    token: str
    conversation_id: uuid.UUID


async def provision_capacity_users(
    run: CapacityRun,
    *,
    count: int,
    settings: Settings,
) -> list[CapacityUser]:
    """Create run-scoped users and conversations directly; tasks still use HTTP."""
    users: list[CapacityUser] = []
    factory = run.database.session_factory
    for index in range(count):
        async with factory() as session:
            user = await UserRepository(session).create(
                email=run.user_email(index),
                password_hash="not-used",
                nickname=None,
            )
            await session.flush()
            conversation = await ConversationService(session, user.id).create("capacity")
            await session.commit()
            token = create_access_token(settings, user.id, int(user.token_version))
            users.append(
                CapacityUser(
                    user_id=user.id,
                    token=token,
                    conversation_id=conversation.id,
                )
            )
    return users


def outcome_from_response(response: httpx.Response) -> RequestOutcome:
    """Extract only status and the public business code; discard the body."""
    business_code: int | None = None
    try:
        payload = response.json()
    except (ValueError, TypeError):
        payload = None
    if isinstance(payload, dict):
        value = payload.get("code")
        if isinstance(value, int) and not isinstance(value, bool):
            business_code = value
    return RequestOutcome(status_code=response.status_code, business_code=business_code)


def task_id_from_response(response: httpx.Response) -> uuid.UUID | None:
    """Read only the public task id from a success envelope."""
    try:
        payload = response.json()
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    if not isinstance(data, dict):
        return None
    raw = data.get("id")
    if not isinstance(raw, str):
        return None
    try:
        return uuid.UUID(raw)
    except ValueError:
        return None


@dataclass(slots=True)
class ConcurrencyProbe:
    """Observe actual in-flight requests instead of assuming worker count."""

    active: int = 0
    max_active: int = 0
    per_user_active: dict[int, int] = field(default_factory=dict)
    per_user_max: dict[int, int] = field(default_factory=dict)

    def enter(self, user_index: int) -> None:
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        current = self.per_user_active.get(user_index, 0) + 1
        self.per_user_active[user_index] = current
        self.per_user_max[user_index] = max(self.per_user_max.get(user_index, 0), current)

    def exit(self, user_index: int) -> None:
        self.active -= 1
        if self.active < 0:
            raise AssertionError("active request counter went negative")
        current = self.per_user_active.get(user_index, 0) - 1
        if current < 0:
            raise AssertionError("per-user request counter went negative")
        self.per_user_active[user_index] = current

    def snapshot(self) -> dict[str, object]:
        return {
            "max_active": self.max_active,
            "max_per_user": max(self.per_user_max.values(), default=0),
            "per_user_max": {
                str(user_index): value for user_index, value in sorted(self.per_user_max.items())
            },
        }


class CapacityTaskClient:
    """loadgen request callable that creates tasks through the real FastAPI route."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        users: Sequence[CapacityUser],
        probe: ConcurrencyProbe,
        *,
        objective_prefix: str = "capacity",
        request_timeout_seconds: float = 30.0,
    ) -> None:
        self.client = client
        self.users = users
        self.probe = probe
        self.objective_prefix = objective_prefix
        self.request_timeout_seconds = request_timeout_seconds

    async def __call__(self, request: LoadRequest) -> RequestOutcome:
        user = self.users[request.user_index]
        self.probe.enter(request.user_index)
        try:
            response = await self.client.post(
                "/api/v1/tasks",
                json={
                    "objective": f"{self.objective_prefix}-{request.index}",
                    "conversation_id": str(user.conversation_id),
                },
                headers={"Authorization": f"Bearer {user.token}"},
                timeout=self.request_timeout_seconds,
            )
            return outcome_from_response(response)
        finally:
            self.probe.exit(request.user_index)


async def create_task_http(
    client: httpx.AsyncClient,
    user: CapacityUser,
    *,
    objective: str,
    idempotency_key: str | None = None,
    conversation_id: uuid.UUID | None = None,
    timeout: float = 30.0,  # noqa: ASYNC109 - passed to httpx, not an asyncio timeout
) -> httpx.Response:
    headers = {"Authorization": f"Bearer {user.token}"}
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    return await client.post(
        "/api/v1/tasks",
        json={
            "objective": objective,
            "conversation_id": str(conversation_id or user.conversation_id),
        },
        headers=headers,
        timeout=timeout,
    )


async def create_conversation_http(
    client: httpx.AsyncClient,
    user: CapacityUser,
    *,
    title: str = "capacity-conversation",
) -> uuid.UUID:
    response = await client.post(
        "/api/v1/conversations",
        json={"title": title},
        headers={"Authorization": f"Bearer {user.token}"},
        timeout=30.0,
    )
    if response.status_code != 201:
        raise AssertionError(f"conversation creation failed with {response.status_code}")
    conversation_id = response.json()["data"]["id"]
    return uuid.UUID(str(conversation_id))


async def db_counts(
    run: CapacityRun,
    *,
    user_ids: Sequence[uuid.UUID] | None = None,
) -> dict[str, object]:
    """Count tasks, pending tasks, runs, user messages and status distribution."""
    async with run.database.session_factory() as session:
        task_filters = [Task.deleted_at.is_(None)]
        if user_ids is not None:
            task_filters.append(Task.user_id.in_(list(user_ids)))
        tasks = int(
            (
                await session.execute(select(func.count()).select_from(Task).where(*task_filters))
            ).scalar_one()
        )
        pending = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(Task)
                    .where(*task_filters, Task.status == "pending")
                )
            ).scalar_one()
        )
        completed = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(Task)
                    .where(*task_filters, Task.status == "completed")
                )
            ).scalar_one()
        )
        runs = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(ExecutionRun)
                    .join(Task, Task.id == ExecutionRun.task_id)
                    .where(*task_filters)
                )
            ).scalar_one()
        )
        user_messages = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(Message)
                    .where(
                        Message.role == "user",
                        Message.user_id.in_(list(user_ids)) if user_ids is not None else True,
                    )
                )
            ).scalar_one()
        )
        status_rows = (
            await session.execute(
                select(Task.status, func.count())
                .where(*task_filters)
                .group_by(Task.status)
                .order_by(Task.status)
            )
        ).all()
    return {
        "tasks": tasks,
        "pending_tasks": pending,
        "completed_tasks": completed,
        "runs": runs,
        "user_messages": user_messages,
        "task_statuses": {str(status): int(count) for status, count in status_rows},
    }


async def task_ids_for_user(run: CapacityRun, user_id: uuid.UUID) -> list[uuid.UUID]:
    async with run.database.session_factory() as session:
        rows = (
            await session.execute(
                select(Task.id).where(Task.user_id == user_id).order_by(Task.created_at, Task.id)
            )
        ).all()
    return [row.id for row in rows]


async def wait_for_task_status(
    run: CapacityRun,
    task_ids: Sequence[uuid.UUID],
    *,
    expected: str,
    count: int,
    timeout_seconds: float = 30.0,
) -> None:
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    while True:
        async with run.database.session_factory() as session:
            rows = (
                await session.execute(
                    select(Task.id, Task.status).where(Task.id.in_(list(task_ids)))
                )
            ).all()
        matching = sum(1 for _task_id, status in rows if status == expected)
        if matching >= count:
            return
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError(f"task status wait timed out: {rows}")
        await asyncio.sleep(0.02)


def pool_snapshot(engine: AsyncEngine) -> dict[str, int]:
    pool = engine.pool
    return {
        "size": int(pool.size()),
        "checkedout": int(pool.checkedout()),
        "overflow": int(pool.overflow()),
    }


@asynccontextmanager
async def sample_pool(
    engine: AsyncEngine,
    *,
    interval_seconds: float = 0.01,
) -> AsyncIterator[list[dict[str, int]]]:
    samples: list[dict[str, int]] = []
    stop = asyncio.Event()

    async def loop() -> None:
        while not stop.is_set():
            samples.append(pool_snapshot(engine))
            await asyncio.sleep(interval_seconds)

    task = asyncio.create_task(loop(), name="capacity-pool-sampler")
    try:
        yield samples
    finally:
        stop.set()
        await asyncio.gather(task, return_exceptions=True)


def summarize_pool(samples: Sequence[dict[str, int]]) -> dict[str, int]:
    if not samples:
        return {"max_checkedout": 0, "max_overflow": 0, "size": 0}
    return {
        "max_checkedout": max(sample["checkedout"] for sample in samples),
        "max_overflow": max(sample["overflow"] for sample in samples),
        "size": max(sample["size"] for sample in samples),
    }


def _git_head() -> str | None:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip() or None if result.returncode == 0 else None


def environment_payload(
    run: CapacityRun,
    settings: Settings,
    *,
    load: dict[str, object] | None = None,
) -> dict[str, object]:
    url = run.database.engine.url
    return {
        "capacity_run_id": run.run_id,
        "git_head": _git_head(),
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "postgres_version": run.postgres_version,
        "database": {
            "host": url.host,
            "port": url.port,
            "name": url.database,
        },
        "settings": {
            "environment": settings.environment,
            "max_user_pending_tasks": settings.max_user_pending_tasks,
            "max_global_pending_tasks": settings.max_global_pending_tasks,
            "max_concurrent_tasks": settings.max_concurrent_tasks,
            "max_user_concurrent": settings.max_user_concurrent,
            "task_admission_lock_timeout_seconds": settings.task_admission_lock_timeout_seconds,
            "task_admission_transaction_timeout_seconds": (
                settings.task_admission_transaction_timeout_seconds
            ),
            "database_pool_size": settings.database_pool_size,
            "database_max_overflow": settings.database_max_overflow,
            "database_pool_timeout_seconds": settings.database_pool_timeout_seconds,
            "database_statement_timeout_seconds": (settings.database_statement_timeout_seconds),
            "database_lock_timeout_seconds": settings.database_lock_timeout_seconds,
        },
        "load": load,
        "recorded_at": datetime.now(UTC).isoformat(),
    }


def write_evidence(
    run: CapacityRun,
    *,
    summary: RunSummary | None = None,
    payload: dict[str, object],
    db_counts_payload: dict[str, object] | None = None,
    environment: dict[str, object] | None = None,
) -> Path:
    """Write evidence without deleting any existing historical run directory."""
    run_dir = EVIDENCE_ROOT / run.run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    existing = [path for path in run_dir.iterdir() if path.name != ".gitkeep"]
    if existing:
        raise RuntimeError(f"capacity evidence directory already exists: {run_dir}")
    (run_dir / "summary.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    if summary is not None:
        summary.write_csv(run_dir / "requests.csv")
    if db_counts_payload is not None:
        (run_dir / "db_counts.json").write_text(
            json.dumps(db_counts_payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    if environment is not None:
        (run_dir / "environment.json").write_text(
            json.dumps(environment, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    return run_dir


__all__ = [
    "CapacityTaskClient",
    "CapacityUser",
    "ConcurrencyProbe",
    "EVIDENCE_ROOT",
    "capacity_app_settings",
    "capacity_http_app",
    "create_conversation_http",
    "create_task_http",
    "db_counts",
    "environment_payload",
    "outcome_from_response",
    "pool_snapshot",
    "provision_capacity_users",
    "sample_pool",
    "summarize_pool",
    "task_id_from_response",
    "task_ids_for_user",
    "wait_for_task_status",
    "write_evidence",
]
