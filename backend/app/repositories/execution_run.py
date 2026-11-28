"""Execution run persistence: lease acquisition, fencing, optimistic locking."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import CursorResult, and_, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models.execution_run import ExecutionRun
from app.models.task import Task
from app.models.user import User


def _now() -> datetime:
    return datetime.now(UTC)


ACTIVE_RUN_STATUSES = ("pending", "running", "waiting_approval")
TERMINAL_RUN_STATUSES = ("completed", "failed", "cancelled")


@dataclass(frozen=True)
class LeaseFence:
    """Proof of execution ownership. Passed to every execution-side write."""

    owner: str
    generation: int


@dataclass(frozen=True)
class ClaimedRun:
    """已领取的 pending Run，携带用户级准入结果。"""

    run_id: uuid.UUID
    task_id: uuid.UUID
    user_id: uuid.UUID
    fence: LeaseFence


def _lease_expiry(ttl_seconds: int) -> Any:
    """基于 PostgreSQL 数据库时间的租约截止时间；绝不使用应用进程时钟。"""
    return func.clock_timestamp() + text("make_interval(secs => :ttl_seconds)").bindparams(
        ttl_seconds=int(ttl_seconds)
    )


async def _db_now(session: AsyncSession) -> datetime:
    """获取真实的数据库当前时间。

    `now()` 是事务开始时间；事务若在行锁上等待，之后用 `now()` 判断租约
    是否过期会使用过旧的时间。所有租约有效性判断必须使用在获得行锁之后
    采样的 `clock_timestamp()`。
    """
    return cast(datetime, (await session.execute(select(func.clock_timestamp()))).scalar_one())


async def _lock_run_state(session: AsyncSession, run_id: uuid.UUID) -> Any:
    """锁定 Run 行并返回 lease 判定所需的最小列。"""
    return (
        await session.execute(
            select(
                ExecutionRun.execution_owner,
                ExecutionRun.lease_generation,
                ExecutionRun.status,
                ExecutionRun.lease_expires_at,
            )
            .where(ExecutionRun.id == run_id)
            .with_for_update()
        )
    ).first()


class ExecutionRunRepository:
    def __init__(self, session: AsyncSession, user_id: uuid.UUID | None = None) -> None:
        self.session = session
        self.user_id = user_id

    async def create(
        self,
        *,
        task_id: uuid.UUID,
        run_number: int,
        thread_id: str,
        run_id: uuid.UUID | None = None,
    ) -> ExecutionRun:
        run = ExecutionRun(
            id=run_id or uuid.uuid4(),
            task_id=task_id,
            run_number=run_number,
            thread_id=thread_id,
            status="pending",
        )
        self.session.add(run)
        await self.session.flush()
        return run

    async def create_initial(self, *, task_id: uuid.UUID) -> ExecutionRun:
        """Create run_number=1 with a server-generated, globally unique thread_id."""
        run_id = uuid.uuid4()
        return await self.create(
            task_id=task_id,
            run_number=1,
            thread_id=f"tf-{task_id}-{run_id}",
            run_id=run_id,
        )

    async def get_by_id(self, run_id: uuid.UUID) -> ExecutionRun | None:
        result = await self.session.execute(select(ExecutionRun).where(ExecutionRun.id == run_id))
        return result.scalar_one_or_none()

    async def acquire_lease(
        self,
        run_id: uuid.UUID,
        *,
        owner: str,
        ttl_seconds: int,
    ) -> LeaseFence | None:
        """Atomically claim an idle/expired run. Returns the new fence or None.

        The condition UPDATE is atomic in PostgreSQL: only one concurrent caller
        can transition an idle/expired lease, and each acquisition increments
        lease_generation so stale holders are fenced out of later writes.
        """
        row = await _lock_run_state(self.session, run_id)
        if row is None:
            return None
        current_owner, _current_generation, status, expires_at = row
        if status not in ACTIVE_RUN_STATUSES:
            return None
        # 行锁已获取，此时采样的数据库时间才是有效的租约判断基准。
        db_now = await _db_now(self.session)
        if current_owner is not None and expires_at is not None and expires_at > db_now:
            return None
        result = await self.session.execute(
            update(ExecutionRun)
            .where(ExecutionRun.id == run_id)
            .values(
                execution_owner=owner,
                lease_expires_at=_lease_expiry(ttl_seconds),
                heartbeat_at=func.clock_timestamp(),
                lease_generation=ExecutionRun.lease_generation + 1,
                version=ExecutionRun.version + 1,
                updated_at=func.clock_timestamp(),
            )
            .returning(ExecutionRun.lease_generation)
        )
        generation = result.scalar_one_or_none()
        if generation is None:
            return None
        return LeaseFence(owner=owner, generation=generation)

    async def renew_lease(self, run_id: uuid.UUID, fence: LeaseFence, *, ttl_seconds: int) -> bool:
        """Renew only a still-valid lease held by this exact fence."""
        row = await _lock_run_state(self.session, run_id)
        if row is None:
            return False
        current_owner, generation, status, expires_at = row
        if (
            current_owner != fence.owner
            or generation != fence.generation
            or status not in ACTIVE_RUN_STATUSES
        ):
            return False
        # 过期租约绝不能被旧执行者复活；必须在获得行锁后采样数据库时间。
        db_now = await _db_now(self.session)
        if expires_at is None or expires_at <= db_now:
            return False
        result = await self.session.execute(
            update(ExecutionRun)
            .where(ExecutionRun.id == run_id)
            .values(
                heartbeat_at=func.clock_timestamp(),
                lease_expires_at=_lease_expiry(ttl_seconds),
                updated_at=func.clock_timestamp(),
            )
        )
        return bool(cast(CursorResult[Any], result).rowcount)

    async def release_lease(self, run_id: uuid.UUID, fence: LeaseFence) -> bool:
        result = await self.session.execute(
            update(ExecutionRun)
            .where(
                ExecutionRun.id == run_id,
                ExecutionRun.execution_owner == fence.owner,
                ExecutionRun.lease_generation == fence.generation,
            )
            .values(
                execution_owner=None,
                lease_expires_at=None,
                updated_at=func.clock_timestamp(),
            )
        )
        return bool(cast(CursorResult[Any], result).rowcount)

    async def update_status_fenced(
        self,
        run_id: uuid.UUID,
        fence: LeaseFence,
        *,
        new_status: str,
        expected_from: str | None = None,
    ) -> bool:
        """Execution-side status change, guarded by the lease fence.

        Returns False if the lease was taken over (stale executor) or expired
        and reassigned; such writes must be discarded by the caller.
        """
        row = await _lock_run_state(self.session, run_id)
        if row is None:
            return False
        current_owner, generation, status, expires_at = row
        if (
            current_owner != fence.owner
            or generation != fence.generation
            or status not in ACTIVE_RUN_STATUSES
            or (expected_from is not None and status != expected_from)
        ):
            return False
        db_now = await _db_now(self.session)
        if expires_at is None or expires_at <= db_now:
            return False
        result = await self.session.execute(
            update(ExecutionRun)
            .where(ExecutionRun.id == run_id)
            .values(
                status=new_status,
                version=ExecutionRun.version + 1,
                updated_at=func.clock_timestamp(),
            )
        )
        return bool(cast(CursorResult[Any], result).rowcount)

    async def _count_active_for_user(self, user_id: uuid.UUID) -> int:
        result = await self.session.execute(
            select(func.count())
            .select_from(ExecutionRun)
            .join(Task, Task.id == ExecutionRun.task_id)
            .where(
                Task.user_id == user_id,
                or_(
                    ExecutionRun.status.in_(("running", "waiting_approval")),
                    and_(
                        ExecutionRun.status == "pending",
                        ExecutionRun.execution_owner.is_not(None),
                        ExecutionRun.lease_expires_at.is_not(None),
                        ExecutionRun.lease_expires_at > func.clock_timestamp(),
                    ),
                ),
            )
        )
        return int(result.scalar_one())

    async def count_active_for_user(self, user_id: uuid.UUID) -> int:
        """Active execution count used by admission checks (no cross-process claim)."""
        return await self._count_active_for_user(user_id)

    async def claim_next_pending(
        self,
        *,
        owner: str,
        ttl_seconds: int,
        max_user_concurrent: int,
    ) -> ClaimedRun | None:
        """Admit and claim one pending Run under a PostgreSQL user row lock.

        The user row lock serializes admission for one user across processes.
        The candidate query excludes users already at their active limit, so a
        saturated user does not block claims for other users. The lease is
        acquired in the same transaction as admission; callers must commit.
        """
        active_alias = aliased(ExecutionRun)
        task_alias = aliased(Task)
        active_count = (
            select(func.count())
            .select_from(active_alias)
            .join(task_alias, task_alias.id == active_alias.task_id)
            .where(
                task_alias.user_id == Task.user_id,
                task_alias.deleted_at.is_(None),
                task_alias.status.in_(("pending", "running", "waiting_approval")),
                or_(
                    active_alias.status.in_(("running", "waiting_approval")),
                    and_(
                        active_alias.status == "pending",
                        active_alias.execution_owner.is_not(None),
                        active_alias.lease_expires_at.is_not(None),
                        active_alias.lease_expires_at > func.clock_timestamp(),
                    ),
                ),
            )
            .correlate(Task)
            .scalar_subquery()
        )
        candidate = (
            select(ExecutionRun.id, ExecutionRun.task_id, Task.user_id)
            .join(Task, Task.id == ExecutionRun.task_id)
            .where(
                ExecutionRun.status == "pending",
                Task.status.in_(("pending", "running", "waiting_approval")),
                Task.deleted_at.is_(None),
                # pending Run 可能已带有有效租约（已领取但尚未开始）。它属于
                # 活动执行，绝不能再次成为候选，否则会遮蔽其他可领取的 Run。
                or_(
                    ExecutionRun.execution_owner.is_(None),
                    ExecutionRun.lease_expires_at.is_(None),
                    ExecutionRun.lease_expires_at < func.clock_timestamp(),
                ),
                active_count < max_user_concurrent,
            )
            .order_by(Task.priority.asc(), ExecutionRun.created_at.asc())
            .limit(1)
        )
        row = (await self.session.execute(candidate)).first()
        if row is None:
            return None
        run_id, task_id, user_id = row

        # 加锁顺序：users -> execution_runs。任务创建也先锁同一用户行，
        # 从而避免创建与领取之间的死锁。
        locked_user = (
            await self.session.execute(select(User.id).where(User.id == user_id).with_for_update())
        ).scalar_one_or_none()
        if locked_user is None:
            return None
        if await self._count_active_for_user(user_id) >= max_user_concurrent:
            return None

        # 候选行可能已被其他事务修改；锁行后用数据库时间重新判定。
        locked_row = await _lock_run_state(self.session, run_id)
        if locked_row is None:
            return None
        current_owner, _current_generation, status, expires_at = locked_row
        if status != "pending":
            return None
        db_now = await _db_now(self.session)
        if current_owner is not None and expires_at is not None and expires_at > db_now:
            return None

        result = await self.session.execute(
            update(ExecutionRun)
            .where(ExecutionRun.id == run_id)
            .values(
                execution_owner=owner,
                lease_expires_at=_lease_expiry(ttl_seconds),
                heartbeat_at=func.clock_timestamp(),
                lease_generation=ExecutionRun.lease_generation + 1,
                version=ExecutionRun.version + 1,
                updated_at=func.clock_timestamp(),
            )
            .returning(ExecutionRun.lease_generation, ExecutionRun.task_id)
        )
        claimed = result.first()
        if claimed is None:
            return None
        return ClaimedRun(
            run_id=run_id,
            task_id=claimed.task_id,
            user_id=user_id,
            fence=LeaseFence(owner=owner, generation=claimed.lease_generation),
        )

    async def get_active_by_task(self, task_id: uuid.UUID) -> ExecutionRun | None:
        result = await self.session.execute(
            select(ExecutionRun).where(
                ExecutionRun.task_id == task_id,
                ExecutionRun.status.in_(ACTIVE_RUN_STATUSES),
            )
        )
        return result.scalar_one_or_none()

    async def cancel_active_for_task(self, task_id: uuid.UUID) -> ExecutionRun | None:
        """Cancel the task's active run in the caller's transaction."""
        result = await self.session.execute(
            select(ExecutionRun)
            .where(
                ExecutionRun.task_id == task_id,
                ExecutionRun.status.in_(ACTIVE_RUN_STATUSES),
            )
            .with_for_update()
        )
        run = result.scalar_one_or_none()
        if run is None:
            return None
        # The caller already holds the Run row lock; sample DB time afterwards.
        now = await _db_now(self.session)
        run.status = "cancelled"
        run.completed_at = now
        run.version += 1
        run.updated_at = now
        await self.session.flush()
        return run

    async def update_status_optimistic(
        self,
        run_id: uuid.UUID,
        *,
        new_status: str,
        expected_version: int,
    ) -> bool:
        result = await self.session.execute(
            update(ExecutionRun)
            .where(ExecutionRun.id == run_id, ExecutionRun.version == expected_version)
            .values(status=new_status, version=ExecutionRun.version + 1, updated_at=_now())
        )
        return bool(cast(CursorResult[Any], result).rowcount)
