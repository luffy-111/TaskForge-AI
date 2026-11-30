"""Batch 03-A Coordinator / 租约 / Heartbeat 集成测试。

本模块在共享 pgserver 实例上创建独立临时 PostgreSQL 16 数据库，并用 Alembic
迁移，避免领取到其他测试的残留数据。测试不执行 TRUNCATE：只创建唯一用户，
并在 finally 中按用户级联删除自己创建的数据。
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import replace

import psycopg
import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.agent.coordinator import ExecutionCoordinator
from app.agent.errors import CoordinatorStoppedError, RuntimeNotConfiguredError
from app.agent.manager import ExecutionContext, ExecutionManager, ExecutionOutcome
from app.agent.recovery import RecoveryService
from app.main import create_app
from app.models.execution_run import ExecutionRun
from app.models.task import Task
from app.models.task_event import TaskEvent
from app.models.user import User
from app.repositories.execution_run import ClaimedRun, ExecutionRunRepository, LeaseFence
from app.repositories.task import TaskRepository
from app.repositories.user import UserRepository
from app.services.approval import ApprovalService
from app.services.run import RunStateService
from tests.conftest import BACKEND_DIR, TEST_SECRET, make_settings

_PRIORITY_BASE = -100


@pytest.fixture(scope="module")
def coordinator_db_url(pg_uri: str) -> Iterator[str]:
    """为当前模块创建独立数据库并完成迁移，模块结束后删除。"""
    base_url = make_url(pg_uri)
    name = f"tf_03a_{uuid.uuid4().hex[:12]}"
    admin_dsn = base_url.set(database="postgres", drivername="postgresql").render_as_string(
        hide_password=False
    )
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    try:
        database_url = base_url.set(
            database=name, drivername="postgresql+asyncpg"
        ).render_as_string(hide_password=False)
        env = os.environ.copy()
        env["DATABASE_URL"] = database_url
        env["JWT_SECRET_KEY"] = TEST_SECRET
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=BACKEND_DIR,
            env=env,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            raise RuntimeError(f"alembic upgrade failed: {result.stderr[-2000:]}")
        yield database_url
    finally:
        with psycopg.connect(admin_dsn, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest_asyncio.fixture
async def runtime_engine(coordinator_db_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(coordinator_db_url, pool_size=5, max_overflow=5)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def runtime_sessions(
    runtime_engine: AsyncEngine,
) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(runtime_engine, expire_on_commit=False)


async def _seed_run(
    sessions: async_sessionmaker[AsyncSession],
    *,
    objective: str = "runtime-test",
    priority: int = _PRIORITY_BASE,
    user_id: uuid.UUID | None = None,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """创建一个用户（可选复用）、Task 与 pending Run，并返回 ID。"""
    async with sessions() as session:
        if user_id is None:
            user = await UserRepository(session).create(
                email=f"{uuid.uuid4()}@example.invalid",
                password_hash="h",
                nickname=None,
            )
            user_id = user.id
        task = await TaskRepository(session).create(user_id=user_id, objective=objective)
        task.priority = priority
        run = await ExecutionRunRepository(session).create(
            task_id=task.id,
            run_number=1,
            thread_id=f"tf-{task.id}-{uuid.uuid4()}",
        )
        await session.commit()
        return user_id, task.id, run.id


async def _delete_user(sessions: async_sessionmaker[AsyncSession], user_id: uuid.UUID) -> None:
    async with sessions() as session:
        await session.execute(delete(User).where(User.id == user_id))
        await session.commit()


async def _wait_until(
    predicate: Callable[[], bool] | Callable[[], Awaitable[bool]],
    *,
    timeout_seconds: float = 4.0,
) -> None:
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    while True:
        value = predicate()
        if asyncio.iscoroutine(value):
            value = await value
        if value:
            return
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition was not met before timeout")
        await asyncio.sleep(0.01)


class BlockingHandler:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.contexts: list[ExecutionContext] = []

    async def run(self, context: ExecutionContext) -> ExecutionOutcome:
        self.contexts.append(context)
        self.started.set()
        await self.release.wait()
        return ExecutionOutcome(status="completed", final_answer="done")


class ExitingBlockingHandler:
    """Blocking handler that records coroutine exit for slot-release assertions."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.exited = asyncio.Event()
        self.contexts: list[ExecutionContext] = []

    async def run(self, context: ExecutionContext) -> ExecutionOutcome:
        self.contexts.append(context)
        self.started.set()
        try:
            await asyncio.Event().wait()
        finally:
            self.exited.set()


class QuickHandler:
    async def run(self, context: ExecutionContext) -> ExecutionOutcome:
        return ExecutionOutcome(status="completed", final_answer="done")


class CountingHandler:
    def __init__(self) -> None:
        self.calls = 0

    async def run(self, context: ExecutionContext) -> ExecutionOutcome:
        self.calls += 1
        return ExecutionOutcome(status="completed", final_answer="done")


class DelayedCancelHandler:
    """忽略 shutdown 事件；收到取消后仍延迟退出，用于验证停机预算与未确认报告。"""

    def __init__(self, delay_seconds: float = 0.1) -> None:
        self.started = asyncio.Event()
        self.delay_seconds = delay_seconds

    async def run(self, context: ExecutionContext) -> ExecutionOutcome:
        self.started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            await asyncio.sleep(self.delay_seconds)
        return ExecutionOutcome(status="completed", final_answer="late")


def _settings(db_url: str, **overrides: object):
    base: dict[str, object] = {
        "runtime_enabled": True,
        "dispatcher_interval_seconds": 0.02,
        "lease_heartbeat_seconds": 0.1,
        "shutdown_timeout_seconds": 0.2,
    }
    base.update(overrides)
    return make_settings(db_url, **base)


async def _claim_ready(
    sessions: async_sessionmaker[AsyncSession], *, owner: str = "owner"
) -> ClaimedRun | None:
    async with sessions() as session:
        claimed = await ExecutionRunRepository(session).claim_next_pending(
            owner=owner, ttl_seconds=60, max_user_concurrent=3
        )
        await session.commit()
        return claimed


async def test_claim_is_unique_and_sets_owner_and_generation(
    runtime_sessions: async_sessionmaker[AsyncSession],
) -> None:
    user_id, task_id, run_id = await _seed_run(runtime_sessions)
    try:
        claimed = await _claim_ready(runtime_sessions, owner="owner-a")
        assert claimed is not None
        assert claimed.run_id == run_id and claimed.task_id == task_id
        assert claimed.user_id == user_id
        assert claimed.fence.owner == "owner-a" and claimed.fence.generation == 1

        # 第二个领取者拿不到任何 Run：唯一的 Run 已带有有效租约。
        assert await _claim_ready(runtime_sessions, owner="owner-b") is None

        async with runtime_sessions() as session:
            run = await session.get(ExecutionRun, run_id)
            assert run is not None
            assert run.execution_owner == "owner-a"
            assert run.lease_generation == 1
            assert run.heartbeat_at is not None
            assert run.lease_expires_at is not None
    finally:
        await _delete_user(runtime_sessions, user_id)


async def test_claimed_pending_run_does_not_shadow_other_users(
    runtime_sessions: async_sessionmaker[AsyncSession],
) -> None:
    """已领取但尚未启动的 Run 必须被跳过，而不是阻塞队列。"""
    first_user, _, _ = await _seed_run(runtime_sessions, priority=-100)
    second_user, _, second_run = await _seed_run(runtime_sessions, priority=-99)
    try:
        assert (await _claim_ready(runtime_sessions, owner="owner-a")) is not None
        claimed = await _claim_ready(runtime_sessions, owner="owner-b")
        assert claimed is not None
        assert claimed.run_id == second_run
    finally:
        await _delete_user(runtime_sessions, first_user)
        await _delete_user(runtime_sessions, second_user)


async def test_concurrent_claims_have_one_winner(
    runtime_sessions: async_sessionmaker[AsyncSession],
) -> None:
    user_id, _, run_id = await _seed_run(runtime_sessions)
    try:

        async def claim(owner: str) -> ClaimedRun | None:
            async with runtime_sessions() as session:
                result = await ExecutionRunRepository(session).claim_next_pending(
                    owner=owner, ttl_seconds=60, max_user_concurrent=3
                )
                await session.commit()
                return result

        claims = await asyncio.gather(claim("a"), claim("b"))
        assert sum(1 for item in claims if item is not None) == 1
        assert {item.run_id for item in claims if item is not None} == {run_id}
    finally:
        await _delete_user(runtime_sessions, user_id)


async def test_user_admission_is_atomic_and_does_not_block_other_users(
    runtime_sessions: async_sessionmaker[AsyncSession],
) -> None:
    user_id, _, first_run = await _seed_run(runtime_sessions, priority=-100)
    other_user, _, other_run = await _seed_run(runtime_sessions, priority=-96)
    try:
        saturated_order = [first_run]
        for index in range(3):
            _, _, extra_run = await _seed_run(
                runtime_sessions,
                user_id=user_id,
                objective=f"saturated-{index}",
                priority=-99 + index,
            )
            saturated_order.append(extra_run)

        claims = [await _claim_ready(runtime_sessions, owner="owner") for _ in range(4)]
        assert all(item is not None for item in claims)
        first_three = [item for item in claims[:3] if item is not None]
        # 用户在第 3 次领取后达到上限；其第 4 个 pending Run 必须保持
        # pending，而不能阻塞其他用户。
        assert {item.run_id for item in first_three} == set(saturated_order[:3])
        fourth = claims[3]
        assert fourth is not None and fourth.run_id == other_run
        assert await _run_status(runtime_sessions, saturated_order[3]) == "pending"
    finally:
        await _delete_user(runtime_sessions, user_id)
        await _delete_user(runtime_sessions, other_user)


async def test_start_and_finish_are_fenced_and_evented(
    runtime_sessions: async_sessionmaker[AsyncSession],
) -> None:
    user_id, task_id, run_id = await _seed_run(runtime_sessions)
    try:
        claimed = await _claim_ready(runtime_sessions)
        assert claimed is not None
        states = RunStateService(runtime_sessions)
        assert await states.start_run(claimed) is True
        assert await states.start_run(claimed) is False

        async with runtime_sessions() as session:
            task = await session.get(Task, task_id)
            run = await session.get(ExecutionRun, run_id)
            assert task is not None and task.status == "running"
            assert run is not None and run.status == "running"
            assert await _event_types(session, run_id) == ["run_started"]

        assert await states.finish_run(claimed, status="completed", final_answer="42") is True
        async with runtime_sessions() as session:
            task = await session.get(Task, task_id)
            run = await session.get(ExecutionRun, run_id)
            assert task is not None and task.status == "completed"
            assert task.final_answer == "42"
            assert run is not None and run.status == "completed"
            assert await _event_types(session, run_id) == ["run_started", "run_completed"]

        stale = replace(claimed, fence=LeaseFence(owner="owner", generation=2))
        assert await states.finish_run(stale, status="failed", failure_reason="stale") is False
    finally:
        await _delete_user(runtime_sessions, user_id)


async def test_finish_completed_requires_answer_and_persists_public_preview(
    runtime_sessions: async_sessionmaker[AsyncSession],
) -> None:
    """finish_run 不得写入空成功终态；合法回答必须进入事件预览。"""
    user_id, task_id, run_id = await _seed_run(runtime_sessions)
    try:
        claimed = await _claim_ready(runtime_sessions)
        assert claimed is not None and claimed.run_id == run_id
        states = RunStateService(runtime_sessions)
        assert await states.start_run(claimed) is True

        with pytest.raises(ValueError):
            await states.finish_run(claimed, status="completed", final_answer="   ")
        async with runtime_sessions() as session:
            run = await session.get(ExecutionRun, run_id)
            assert run is not None and run.status == "running"
            assert await _event_count(session, run_id, "run_completed") == 0

        assert (
            await states.finish_run(claimed, status="completed", final_answer="  最终答案  ")
            is True
        )
        async with runtime_sessions() as session:
            task = await session.get(Task, task_id)
            run = await session.get(ExecutionRun, run_id)
            assert task is not None and task.status == "completed"
            assert task.final_answer == "最终答案"
            assert run is not None and run.status == "completed"
            event = (
                await session.execute(
                    select(TaskEvent).where(
                        TaskEvent.run_id == run_id,
                        TaskEvent.event_type == "run_completed",
                    )
                )
            ).scalar_one()
            assert event.event_data is not None
            assert event.event_data["final_answer_preview"] == "最终答案"
    finally:
        await _delete_user(runtime_sessions, user_id)


async def test_cancelled_run_cannot_be_finished_by_executor(
    runtime_sessions: async_sessionmaker[AsyncSession],
) -> None:
    """用户取消不是业务失败，且必须优先于执行侧迟到的终态写入。"""
    user_id, task_id, run_id = await _seed_run(runtime_sessions)
    try:
        claimed = await _claim_ready(runtime_sessions)
        assert claimed is not None
        states = RunStateService(runtime_sessions)
        assert await states.start_run(claimed) is True

        async with runtime_sessions() as session:
            cancelled = await TaskRepository(session, user_id).cancel_if_cancellable(task_id)
            assert cancelled is not None
            run = await ExecutionRunRepository(session).cancel_active_for_task(task_id)
            assert run is not None
            await session.commit()

        assert await states.finish_run(claimed, status="completed", final_answer="late") is False
        assert await states.finish_run(claimed, status="failed", failure_reason="late") is False
        async with runtime_sessions() as session:
            task = await session.get(Task, task_id)
            run = await session.get(ExecutionRun, run_id)
            assert task is not None and task.status == "cancelled"
            assert run is not None and run.status == "cancelled"
            assert await _event_count(session, run_id, "run_completed") == 0
            assert await _event_count(session, run_id, "run_failed") == 0
    finally:
        await _delete_user(runtime_sessions, user_id)


async def _event_types(session: AsyncSession, run_id: uuid.UUID) -> list[str]:
    events = (
        (
            await session.execute(
                select(TaskEvent)
                .where(TaskEvent.run_id == run_id)
                .order_by(TaskEvent.sequence_number)
            )
        )
        .scalars()
        .all()
    )
    return [event.event_type for event in events]


async def _wait_for_any_row_lock_waiter(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    for _ in range(500):
        async with sessions() as session:
            pid = (
                await session.execute(
                    text(
                        """
                        SELECT pid FROM pg_stat_activity
                        WHERE datname = current_database()
                          AND wait_event_type = 'Lock'
                          AND pid <> pg_backend_pid()
                        LIMIT 1
                        """
                    )
                )
            ).scalar_one_or_none()
        if pid is not None:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("start_run did not block on the execution run row lock")


async def test_start_run_rejects_expired_lease_after_lock_wait(
    runtime_sessions: async_sessionmaker[AsyncSession],
) -> None:
    """执行启动事务等待 Run 行锁期间租约过期时，必须回滚而不是启动过期租约。"""
    user_id, task_id, run_id = await _seed_run(runtime_sessions)
    try:
        claimed = await _claim_ready(runtime_sessions)
        assert claimed is not None
        states = RunStateService(runtime_sessions)
        async with runtime_sessions() as lock_session:
            await lock_session.execute(
                select(ExecutionRun.id).where(ExecutionRun.id == run_id).with_for_update()
            )
            start_task = asyncio.create_task(states.start_run(claimed))
            await _wait_for_any_row_lock_waiter(runtime_sessions)
            await lock_session.execute(
                update(ExecutionRun)
                .where(ExecutionRun.id == run_id)
                .values(lease_expires_at=func.clock_timestamp() + text("interval '0.05 seconds'"))
            )
            for _ in range(500):
                expired = (
                    await lock_session.execute(
                        select(func.clock_timestamp() > ExecutionRun.lease_expires_at).where(
                            ExecutionRun.id == run_id
                        )
                    )
                ).scalar_one()
                if expired:
                    break
                await asyncio.sleep(0.005)
            else:
                raise AssertionError("lease did not expire while start_run was blocked")
            await lock_session.commit()

        assert await asyncio.wait_for(start_task, timeout=10) is False
        async with runtime_sessions() as session:
            task = await session.get(Task, task_id)
            run = await session.get(ExecutionRun, run_id)
            assert task is not None and task.status == "pending"
            assert run is not None and run.status == "pending"
    finally:
        await _delete_user(runtime_sessions, user_id)


async def test_wrong_owner_or_generation_cannot_renew_or_write(
    runtime_sessions: async_sessionmaker[AsyncSession],
) -> None:
    user_id, _, run_id = await _seed_run(runtime_sessions)
    try:
        claimed = await _claim_ready(runtime_sessions)
        assert claimed is not None
        async with runtime_sessions() as session:
            repo = ExecutionRunRepository(session)
            wrong_owner = LeaseFence(owner="other", generation=claimed.fence.generation)
            wrong_generation = LeaseFence(owner="owner", generation=2)
            assert await repo.renew_lease(run_id, wrong_owner, ttl_seconds=60) is False
            assert await repo.renew_lease(run_id, wrong_generation, ttl_seconds=60) is False
            assert (
                await repo.update_status_fenced(run_id, wrong_owner, new_status="running") is False
            )
            await session.commit()
    finally:
        await _delete_user(runtime_sessions, user_id)


async def test_expired_lease_cannot_be_renewed(
    runtime_sessions: async_sessionmaker[AsyncSession],
) -> None:
    user_id, _, run_id = await _seed_run(runtime_sessions)
    try:
        claimed = await _claim_ready(runtime_sessions)
        assert claimed is not None
        async with runtime_sessions() as session:
            await session.execute(
                update(ExecutionRun)
                .where(ExecutionRun.id == run_id)
                .values(lease_expires_at=func.now() - text("interval '1 hour'"))
            )
            await session.commit()
        async with runtime_sessions() as session:
            assert (
                await ExecutionRunRepository(session).renew_lease(
                    run_id, claimed.fence, ttl_seconds=60
                )
                is False
            )
            await session.commit()
    finally:
        await _delete_user(runtime_sessions, user_id)


async def test_expired_lease_can_be_taken_over_with_higher_generation(
    runtime_sessions: async_sessionmaker[AsyncSession],
) -> None:
    user_id, _, run_id = await _seed_run(runtime_sessions)
    try:
        claimed = await _claim_ready(runtime_sessions, owner="old-owner")
        assert claimed is not None and claimed.fence.generation == 1
        async with runtime_sessions() as session:
            await session.execute(
                update(ExecutionRun)
                .where(ExecutionRun.id == run_id)
                .values(lease_expires_at=func.now() - text("interval '1 hour'"))
            )
            takeover = await ExecutionRunRepository(session).acquire_lease(
                run_id, owner="new-owner", ttl_seconds=60
            )
            await session.commit()
        assert takeover is not None and takeover.generation == 2
        async with runtime_sessions() as session:
            repo = ExecutionRunRepository(session)
            # 旧执行者既不能续约，也不能写执行侧状态。
            assert await repo.renew_lease(run_id, claimed.fence, ttl_seconds=60) is False
            assert (
                await repo.update_status_fenced(run_id, claimed.fence, new_status="running")
                is False
            )
            assert await repo.update_status_fenced(run_id, takeover, new_status="running") is True
            await session.commit()
    finally:
        await _delete_user(runtime_sessions, user_id)


async def test_heartbeat_renews_and_shutdown_leaves_run_non_terminal(
    runtime_sessions: async_sessionmaker[AsyncSession],
) -> None:
    user_id, _, run_id = await _seed_run(runtime_sessions)
    try:
        claimed = await _claim_ready(runtime_sessions)
        assert claimed is not None
        handler = BlockingHandler()
        manager = ExecutionManager(
            session_factory=runtime_sessions,
            run_state=RunStateService(runtime_sessions),
            handler=handler,
            instance_id="owner",
            heartbeat_interval_seconds=0.1,
            lease_ttl_seconds=60,
        )
        record = await manager.start(claimed)
        assert record is not None
        await asyncio.wait_for(handler.started.wait(), timeout=3)
        await asyncio.sleep(0.25)
        async with runtime_sessions() as session:
            run = await session.get(ExecutionRun, run_id)
            assert run is not None and run.status == "running"
            assert run.heartbeat_at is not None
            first_heartbeat = run.heartbeat_at
            assert run.lease_expires_at is not None
        await asyncio.sleep(0.25)
        async with runtime_sessions() as session:
            run = await session.get(ExecutionRun, run_id)
            assert run is not None and run.heartbeat_at is not None
            assert run.heartbeat_at >= first_heartbeat

        await manager.shutdown(timeout_seconds=0.2)
        async with runtime_sessions() as session:
            run = await session.get(ExecutionRun, run_id)
            assert run is not None
            # 停机不是业务失败，且不得释放仍可能被使用的租约。
            assert run.status == "running"
            assert run.execution_owner == "owner"
            assert run.lease_expires_at is not None
            assert await _event_count(session, run_id, "run_failed") == 0
    finally:
        await _delete_user(runtime_sessions, user_id)


async def _event_count(session: AsyncSession, run_id: uuid.UUID, event_type: str) -> int:
    result = await session.execute(
        select(func.count())
        .select_from(TaskEvent)
        .where(TaskEvent.run_id == run_id, TaskEvent.event_type == event_type)
    )
    return int(result.scalar_one())


async def test_lease_lost_cancels_local_execution_without_failed(
    runtime_sessions: async_sessionmaker[AsyncSession],
) -> None:
    user_id, _, run_id = await _seed_run(runtime_sessions)
    try:
        claimed = await _claim_ready(runtime_sessions)
        assert claimed is not None
        handler = BlockingHandler()
        manager = ExecutionManager(
            session_factory=runtime_sessions,
            run_state=RunStateService(runtime_sessions),
            handler=handler,
            instance_id="owner",
            heartbeat_interval_seconds=0.1,
            lease_ttl_seconds=60,
        )
        record = await manager.start(claimed)
        assert record is not None
        await asyncio.wait_for(handler.started.wait(), timeout=3)
        async with runtime_sessions() as session:
            await session.execute(
                update(ExecutionRun)
                .where(ExecutionRun.id == run_id)
                .values(lease_expires_at=func.now() - text("interval '1 hour'"))
            )
            await session.commit()
        await _wait_until(lambda: run_id not in manager.active_run_ids, timeout_seconds=3)
        async with runtime_sessions() as session:
            run = await session.get(ExecutionRun, run_id)
            assert run is not None and run.status == "running"
            assert await _event_count(session, run_id, "run_failed") == 0
    finally:
        await _delete_user(runtime_sessions, user_id)


async def test_heartbeat_failure_during_shutdown_keeps_run_non_terminal(
    runtime_sessions: async_sessionmaker[AsyncSession],
) -> None:
    """停机等待期间心跳失败只取消本地执行，不写 FAILED。"""
    user_id, _, run_id = await _seed_run(runtime_sessions)
    try:
        claimed = await _claim_ready(runtime_sessions)
        assert claimed is not None
        handler = BlockingHandler()
        manager = ExecutionManager(
            session_factory=runtime_sessions,
            run_state=RunStateService(runtime_sessions),
            handler=handler,
            instance_id="owner",
            heartbeat_interval_seconds=0.05,
            lease_ttl_seconds=60,
        )
        record = await manager.start(claimed)
        assert record is not None
        await asyncio.wait_for(handler.started.wait(), timeout=3)

        shutdown_task = asyncio.create_task(manager.shutdown(timeout_seconds=1.0))
        async with runtime_sessions() as session:
            await session.execute(
                update(ExecutionRun)
                .where(ExecutionRun.id == run_id)
                .values(lease_expires_at=func.now() - text("interval '1 second'"))
            )
            await session.commit()
        report = await asyncio.wait_for(shutdown_task, timeout=3)
        assert report.unconfirmed_run_ids == frozenset()
        async with runtime_sessions() as session:
            run = await session.get(ExecutionRun, run_id)
            assert run is not None and run.status == "running"
            assert await _event_count(session, run_id, "run_failed") == 0
    finally:
        await _delete_user(runtime_sessions, user_id)


async def test_coordinator_fails_closed_without_handler(
    runtime_sessions: async_sessionmaker[AsyncSession], coordinator_db_url: str
) -> None:
    coordinator = ExecutionCoordinator(
        settings=_settings(coordinator_db_url),
        session_factory=runtime_sessions,
        handler=None,
    )
    with pytest.raises(RuntimeNotConfiguredError):
        await coordinator.start()
    assert coordinator.manager.active_run_ids == frozenset()


async def test_application_startup_fails_closed_without_handler(
    coordinator_db_url: str,
) -> None:
    """runtime_enabled=true 且没有 Handler 时，应用启动必须失败且不启动 Dispatcher。"""
    app = create_app(
        make_settings(
            coordinator_db_url,
            runtime_enabled=True,
            checkpoint_enabled=False,
        )
    )
    with pytest.raises(RuntimeNotConfiguredError):
        async with app.router.lifespan_context(app):
            pass
    assert app.state.coordinator is None


async def test_dispatcher_claims_and_completes_pending_run(
    runtime_sessions: async_sessionmaker[AsyncSession], coordinator_db_url: str
) -> None:
    user_id, task_id, run_id = await _seed_run(runtime_sessions)
    coordinator = ExecutionCoordinator(
        settings=_settings(coordinator_db_url),
        session_factory=runtime_sessions,
        handler=QuickHandler(),
    )
    try:
        await coordinator.start()
        await _wait_until(
            lambda: _task_is(runtime_sessions, task_id, "completed"),
        )
        async with runtime_sessions() as session:
            run = await session.get(ExecutionRun, run_id)
            assert run is not None and run.status == "completed"
            assert await _event_types(session, run_id) == [
                "run_started",
                "run_completed",
            ]
    finally:
        await coordinator.stop()
        await _delete_user(runtime_sessions, user_id)


async def test_dispatcher_respects_process_slots(
    runtime_sessions: async_sessionmaker[AsyncSession], coordinator_db_url: str
) -> None:
    first_user, first_task, _ = await _seed_run(runtime_sessions, priority=-100)
    second_user, second_task, _ = await _seed_run(runtime_sessions, priority=-99)
    handler = BlockingHandler()
    coordinator = ExecutionCoordinator(
        settings=_settings(coordinator_db_url, max_concurrent_tasks=1),
        session_factory=runtime_sessions,
        handler=handler,
    )
    try:
        await coordinator.start()
        await asyncio.wait_for(handler.started.wait(), timeout=3)
        await asyncio.sleep(0.2)
        # 进程只有一个槽位，因此最多只能启动一个 Run。
        assert len(handler.contexts) == 1
        assert len(coordinator.manager.active_run_ids) == 1
        assert await _task_status(runtime_sessions, second_task) == "pending"

        handler.release.set()
        await _wait_until(
            lambda: _both_completed(runtime_sessions, first_task, second_task),
            timeout_seconds=5,
        )
    finally:
        await coordinator.stop()
        await _delete_user(runtime_sessions, first_user)
        await _delete_user(runtime_sessions, second_user)


async def test_cancelled_handler_exit_releases_single_process_slot(
    runtime_sessions: async_sessionmaker[AsyncSession], coordinator_db_url: str
) -> None:
    """E-6: user cancellation makes the handler exit and returns the local slot."""
    user_id, task_id, run_id = await _seed_run(runtime_sessions)
    handler = ExitingBlockingHandler()
    coordinator = ExecutionCoordinator(
        settings=_settings(coordinator_db_url, max_concurrent_tasks=1),
        session_factory=runtime_sessions,
        handler=handler,
    )
    try:
        await coordinator.start()
        await asyncio.wait_for(handler.started.wait(), timeout=3)
        await _wait_until(lambda: coordinator.available_slots == 0)
        assert coordinator.manager.active_run_ids == frozenset({run_id})

        async with runtime_sessions() as session:
            cancelled = await TaskRepository(session, user_id).cancel_if_cancellable(task_id)
            assert cancelled is not None
            run = await ExecutionRunRepository(session).cancel_active_for_task(task_id)
            assert run is not None
            await session.commit()

        assert coordinator.manager.cancel_local(run_id) is True
        await asyncio.wait_for(handler.exited.wait(), timeout=3)
        await _wait_until(
            lambda: coordinator.available_slots == 1
            and coordinator.manager.active_run_ids == frozenset()
        )
        assert len(handler.contexts) == 1
        assert handler.contexts[0].run_id == run_id
    finally:
        await coordinator.stop()
        await _delete_user(runtime_sessions, user_id)


async def test_dispatcher_backs_off_on_claim_failure(
    runtime_sessions: async_sessionmaker[AsyncSession], coordinator_db_url: str
) -> None:
    """领取失败（如数据库暂时不可用）不得忙等或终止 Dispatcher。"""
    coordinator = ExecutionCoordinator(
        settings=_settings(coordinator_db_url),
        session_factory=runtime_sessions,
        handler=QuickHandler(),
    )
    calls: list[float] = []

    async def failing_claim() -> ClaimedRun | None:
        calls.append(asyncio.get_running_loop().time())
        raise RuntimeError("database unavailable")

    coordinator._claim_one = failing_claim  # type: ignore[method-assign]
    try:
        await coordinator.start()
        await _wait_until(lambda: len(calls) >= 3, timeout_seconds=2)
    finally:
        await coordinator.stop()
    # 事件循环/日志调度会带来少量抖动；断言有界退避而非精确时长。
    assert calls[1] - calls[0] >= 0.01
    assert calls[2] - calls[1] >= 0.02
    assert coordinator.available_slots == coordinator.settings.max_concurrent_tasks


async def test_dispatcher_releases_slot_when_manager_start_fails(
    runtime_sessions: async_sessionmaker[AsyncSession], coordinator_db_url: str
) -> None:
    user_id, _, run_id = await _seed_run(runtime_sessions)
    coordinator = ExecutionCoordinator(
        settings=_settings(coordinator_db_url, max_concurrent_tasks=1),
        session_factory=runtime_sessions,
        handler=QuickHandler(),
    )
    failures = 0

    async def failing_start(claimed: ClaimedRun) -> object:
        nonlocal failures
        failures += 1
        raise RuntimeError("simulated manager start failure")

    coordinator.manager.start = failing_start  # type: ignore[method-assign]
    try:
        await coordinator.start()
        await _wait_until(
            lambda: failures >= 1 and coordinator.available_slots == 1,
            timeout_seconds=5,
        )
        # 槽位已释放；Run 仍是带租约的 pending，等待 TTL 过期后的恢复。
        assert coordinator.manager.active_run_ids == frozenset()
        async with runtime_sessions() as session:
            run = await session.get(ExecutionRun, run_id)
            assert run is not None and run.status == "pending"
            assert run.execution_owner == coordinator.instance_id
    finally:
        await coordinator.stop()
        await _delete_user(runtime_sessions, user_id)


async def test_manager_rejects_start_after_shutdown_begins(
    runtime_sessions: async_sessionmaker[AsyncSession],
) -> None:
    user_id, _, run_id = await _seed_run(runtime_sessions)
    coordinator = ExecutionCoordinator(
        settings=_settings("postgresql+asyncpg://unused/unused"),
        session_factory=runtime_sessions,
        handler=QuickHandler(),
    )
    try:
        claimed = await _claim_ready(runtime_sessions)
        assert claimed is not None
        coordinator.manager.begin_shutdown()
        with pytest.raises(CoordinatorStoppedError):
            await coordinator.manager.start(claimed)
        assert coordinator.manager.active_run_ids == frozenset()
        assert await _run_status(runtime_sessions, run_id) == "pending"
    finally:
        await _delete_user(runtime_sessions, user_id)


async def test_dispatcher_does_not_start_handler_after_stop_during_claim(
    runtime_sessions: async_sessionmaker[AsyncSession], coordinator_db_url: str
) -> None:
    """claim 提交后、Handler 启动前停机：不得创建 Handler，租约留给恢复流程。"""
    user_id, _, run_id = await _seed_run(runtime_sessions)
    handler = CountingHandler()
    coordinator = ExecutionCoordinator(
        settings=_settings(coordinator_db_url, max_concurrent_tasks=1),
        session_factory=runtime_sessions,
        handler=handler,
    )
    original_claim = coordinator._claim_one

    async def claim_then_stop() -> ClaimedRun | None:
        claimed = await original_claim()
        coordinator._stopping.set()
        return claimed

    coordinator._claim_one = claim_then_stop  # type: ignore[method-assign]
    try:
        await coordinator.start()
        await _wait_until(lambda: _run_status(runtime_sessions, run_id), timeout_seconds=5)
        await _wait_until(
            lambda: handler.calls == 0 and coordinator.available_slots == 1,
            timeout_seconds=2,
        )
        assert coordinator.manager.active_run_ids == frozenset()
        async with runtime_sessions() as session:
            run = await session.get(ExecutionRun, run_id)
            assert run is not None and run.status == "pending"
            assert run.execution_owner == coordinator.instance_id
            assert run.lease_expires_at is not None
    finally:
        await coordinator.stop()
        await _delete_user(runtime_sessions, user_id)


async def test_application_lifespan_starts_and_stops_coordinator_cleanly(
    runtime_sessions: async_sessionmaker[AsyncSession], coordinator_db_url: str
) -> None:
    user_id, task_id, run_id = await _seed_run(runtime_sessions)
    app = create_app(
        _settings(
            coordinator_db_url,
            checkpoint_enabled=False,
            dispatcher_interval_seconds=0.02,
            shutdown_timeout_seconds=1.0,
        ),
        execution_handler=QuickHandler(),
    )
    try:
        async with app.router.lifespan_context(app):
            await _wait_until(
                lambda: _task_is(runtime_sessions, task_id, "completed"),
                timeout_seconds=5,
            )
        assert app.state.coordinator is None
        async with runtime_sessions() as session:
            run = await session.get(ExecutionRun, run_id)
            assert run is not None and run.status == "completed"
    finally:
        await _delete_user(runtime_sessions, user_id)


async def test_shutdown_uses_single_budget_and_reports_unconfirmed_handler(
    runtime_sessions: async_sessionmaker[AsyncSession], coordinator_db_url: str
) -> None:
    """取消宽限必须共享总预算；未确认退出不得清空跟踪或写终态。"""
    user_id, task_id, run_id = await _seed_run(runtime_sessions)
    handler = DelayedCancelHandler(delay_seconds=0.1)
    coordinator = ExecutionCoordinator(
        settings=_settings(
            coordinator_db_url,
            shutdown_timeout_seconds=0.2,
            lease_heartbeat_seconds=0.05,
        ),
        session_factory=runtime_sessions,
        handler=handler,
    )
    try:
        await coordinator.start()
        await asyncio.wait_for(handler.started.wait(), timeout=5)
        started_at = time.monotonic()
        report = await coordinator.stop()
        elapsed = time.monotonic() - started_at
        # 行为断言已能区分“二次完整等待”；这里只保留宽松的单调时间上界。
        assert elapsed < 0.6, f"shutdown exceeded single budget: {elapsed:.3f}s"
        assert report.execution.unconfirmed_run_ids == frozenset({run_id})
        assert report.clean is False
        assert run_id in coordinator.manager.active_run_ids
        record = coordinator.manager._records[run_id]
        assert record.shutdown_timed_out is True
        assert record.heartbeat_task is None

        await asyncio.wait_for(record.task, timeout=2)
        async with runtime_sessions() as session:
            run = await session.get(ExecutionRun, run_id)
            assert run is not None and run.status == "running"
            assert await _event_count(session, run_id, "run_failed") == 0
            assert await _event_count(session, run_id, "run_completed") == 0

        # 重复 stop 必须幂等，不重新等待完整预算。
        started_again = time.monotonic()
        second = await coordinator.stop()
        assert time.monotonic() - started_again < 0.1
        assert second.unconfirmed_run_ids == report.unconfirmed_run_ids
        assert await _task_status(runtime_sessions, task_id) == "running"
        with pytest.raises(CoordinatorStoppedError):
            await coordinator.start()
    finally:
        await _delete_user(runtime_sessions, user_id)


async def _task_is(
    sessions: async_sessionmaker[AsyncSession],
    task_id: uuid.UUID,
    status: str,
) -> bool:
    return await _task_status(sessions, task_id) == status


async def _both_completed(
    sessions: async_sessionmaker[AsyncSession],
    first_task: uuid.UUID,
    second_task: uuid.UUID,
) -> bool:
    first = await _task_status(sessions, first_task)
    second = await _task_status(sessions, second_task)
    return first == "completed" and second == "completed"


async def _run_status(sessions: async_sessionmaker[AsyncSession], run_id: uuid.UUID) -> str | None:
    async with sessions() as session:
        run = await session.get(ExecutionRun, run_id)
        return run.status if run is not None else None


async def _task_status(
    sessions: async_sessionmaker[AsyncSession], task_id: uuid.UUID
) -> str | None:
    async with sessions() as session:
        task = await session.get(Task, task_id)
        return task.status if task is not None else None


async def test_recovery_holds_no_lease_until_a_local_slot_is_available(
    runtime_sessions: async_sessionmaker[AsyncSession], coordinator_db_url: str
) -> None:
    user_id, task_id, run_id = await _seed_run(runtime_sessions)
    coordinator = ExecutionCoordinator(
        settings=_settings(coordinator_db_url, max_concurrent_tasks=1),
        session_factory=runtime_sessions,
        handler=QuickHandler(),
    )
    try:
        async with runtime_sessions() as session:
            await session.execute(
                text(
                    "UPDATE execution_runs SET status='running', execution_owner=NULL, "
                    "lease_expires_at=NULL WHERE id=:id"
                ),
                {"id": run_id},
            )
            await session.execute(
                text("UPDATE tasks SET status='running' WHERE id=:id"), {"id": task_id}
            )
            await session.commit()

        recovery = RecoveryService(
            settings=coordinator.settings,
            session_factory=runtime_sessions,
            instance_id=coordinator.instance_id,
            approvals=ApprovalService(session_factory=runtime_sessions),
            admission=coordinator,
        )
        assert await coordinator.try_acquire_execution_slot()
        await recovery.scan_once()
        async with runtime_sessions() as session:
            run = await session.get(ExecutionRun, run_id)
        assert run is not None
        assert run.execution_owner is None
        assert run.lease_generation == 0
        assert run.lease_expires_at is None

        coordinator.release_execution_slot()
        await recovery.scan_once()
        await _wait_until(lambda: _task_is(runtime_sessions, task_id, "completed"))
        async with runtime_sessions() as session:
            run = await session.get(ExecutionRun, run_id)
        assert run is not None
        assert run.lease_generation == 1
        assert run.execution_owner == coordinator.instance_id
    finally:
        await coordinator.stop()
        await _delete_user(runtime_sessions, user_id)


async def test_recovery_shutdown_during_claim_keeps_lease_and_releases_slot(
    runtime_sessions: async_sessionmaker[AsyncSession], coordinator_db_url: str
) -> None:
    """Shutdown after the atomic claim but before Manager start: no execution."""
    user_id, task_id, run_id = await _seed_run(runtime_sessions)
    coordinator = ExecutionCoordinator(
        settings=_settings(coordinator_db_url, max_concurrent_tasks=1),
        session_factory=runtime_sessions,
        handler=QuickHandler(),
    )

    class _StopAfterSlot:
        async def try_acquire_execution_slot(self) -> bool:
            acquired = await coordinator.try_acquire_execution_slot()
            if acquired:
                report = await coordinator.stop()
                assert report.clean
            return acquired

        def release_execution_slot(self) -> None:
            coordinator.release_execution_slot()

        async def start_with_slot(self, claimed: ClaimedRun, resume: dict | None) -> bool:
            return await coordinator.start_with_slot(claimed, resume)

    try:
        recovery = RecoveryService(
            settings=coordinator.settings,
            session_factory=runtime_sessions,
            instance_id=coordinator.instance_id,
            approvals=ApprovalService(session_factory=runtime_sessions),
            admission=_StopAfterSlot(),
        )
        await recovery.scan_once()
        async with runtime_sessions() as session:
            run = await session.get(ExecutionRun, run_id)
            task = await session.get(Task, task_id)
        assert run is not None and task is not None
        assert run.status == "pending"
        assert run.execution_owner == coordinator.instance_id
        assert run.lease_generation == 1
        assert run.lease_expires_at is not None
        assert task.status == "pending"
        assert coordinator.available_slots == 1
    finally:
        await coordinator.stop()
        await _delete_user(runtime_sessions, user_id)


async def test_coordinator_shutdown_includes_recovery_in_the_single_budget(
    coordinator_db_url: str,
) -> None:
    class _SlowRecovery:
        async def stop(self) -> None:
            await asyncio.sleep(10)

    coordinator = ExecutionCoordinator(
        settings=_settings(
            coordinator_db_url,
            shutdown_timeout_seconds=0.2,
        ),
        session_factory=None,  # type: ignore[arg-type]
        handler=QuickHandler(),
    )
    coordinator.attach_recovery(_SlowRecovery())  # type: ignore[arg-type]
    started = time.monotonic()
    report = await coordinator.stop()
    elapsed = time.monotonic() - started
    assert elapsed < 0.6, f"recovery shutdown exceeded budget: {elapsed:.3f}s"
    assert report.recovery_stopped is False
    assert report.clean is False


async def test_dispatcher_slot_blocks_recovery_until_it_is_released(
    runtime_sessions: async_sessionmaker[AsyncSession], coordinator_db_url: str
) -> None:
    first_user, first_task, _ = await _seed_run(runtime_sessions, priority=-100)
    second_user, second_task, second_run = await _seed_run(runtime_sessions, priority=-99)
    handler = BlockingHandler()
    coordinator = ExecutionCoordinator(
        settings=_settings(coordinator_db_url, max_concurrent_tasks=1),
        session_factory=runtime_sessions,
        handler=handler,
    )
    try:
        await coordinator.start()
        await asyncio.wait_for(handler.started.wait(), timeout=5)
        assert coordinator.manager.active_run_ids != frozenset()

        async with runtime_sessions() as session:
            await session.execute(
                text(
                    "UPDATE execution_runs SET status='running', execution_owner=NULL, "
                    "lease_expires_at=NULL WHERE id=:id"
                ),
                {"id": second_run},
            )
            await session.execute(
                text("UPDATE tasks SET status='running' WHERE id=:id"), {"id": second_task}
            )
            await session.commit()
        recovery = RecoveryService(
            settings=coordinator.settings,
            session_factory=runtime_sessions,
            instance_id=coordinator.instance_id,
            approvals=ApprovalService(session_factory=runtime_sessions),
            admission=coordinator,
        )
        await recovery.scan_once()
        async with runtime_sessions() as session:
            run = await session.get(ExecutionRun, second_run)
        assert run is not None and run.execution_owner is None
        assert run.lease_generation == 0

        handler.release.set()
        await _wait_until(lambda: _task_is(runtime_sessions, first_task, "completed"))

        async def scan_until_second_completes() -> bool:
            await recovery.scan_once()
            return await _task_is(runtime_sessions, second_task, "completed")

        await _wait_until(scan_until_second_completes, timeout_seconds=5)
        async with runtime_sessions() as session:
            run = await session.get(ExecutionRun, second_run)
        assert run is not None and run.lease_generation == 1
    finally:
        await coordinator.stop()
        await _delete_user(runtime_sessions, first_user)
        await _delete_user(runtime_sessions, second_user)
