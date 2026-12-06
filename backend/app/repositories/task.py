"""Task persistence with user isolation and optimistic locking."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import CursorResult, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.task import Task

CANCELLABLE_STATUSES = ("pending", "running", "waiting_approval")
EXECUTING_STATUSES = ("running", "waiting_approval")


def _now() -> datetime:
    return datetime.now(UTC)


class TaskRepository:
    def __init__(self, session: AsyncSession, user_id: uuid.UUID | None = None) -> None:
        self.session = session
        self.user_id = user_id

    async def create(
        self,
        *,
        user_id: uuid.UUID,
        objective: str,
        conversation_id: uuid.UUID | None = None,
        config: dict[str, object] | None = None,
        idempotency_key: str | None = None,
        idempotency_fingerprint: str | None = None,
    ) -> Task:
        task = Task(
            user_id=user_id,
            objective=objective,
            conversation_id=conversation_id,
            config=config,
            idempotency_key=idempotency_key,
            idempotency_fingerprint=idempotency_fingerprint,
            status="pending",
            total_cost=None,
            cost_status="unknown",
        )
        self.session.add(task)
        await self.session.flush()
        return task

    async def get_by_id(self, task_id: uuid.UUID) -> Task | None:
        stmt = select(Task).where(Task.id == task_id, Task.deleted_at.is_(None))
        if self.user_id is not None:
            stmt = stmt.where(Task.user_id == self.user_id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_idempotency_key(self, user_id: uuid.UUID, key: str) -> Task | None:
        result = await self.session.execute(
            select(Task).where(Task.user_id == user_id, Task.idempotency_key == key)
        )
        return result.scalar_one_or_none()

    async def get_by_id_for_update(self, task_id: uuid.UUID) -> Task | None:
        if self.user_id is None:
            raise RuntimeError("get_by_id_for_update requires a scoped user_id")
        result = await self.session.execute(
            select(Task)
            .where(
                Task.id == task_id,
                Task.user_id == self.user_id,
                Task.deleted_at.is_(None),
            )
            .with_for_update()
        )
        return result.scalar_one_or_none()

    async def get_by_id_any(self, task_id: uuid.UUID) -> Task | None:
        """Owned lookup including soft-deleted rows (for idempotent DELETE/40905)."""
        if self.user_id is None:
            raise RuntimeError("get_by_id_any requires a scoped user_id")
        result = await self.session.execute(
            select(Task).where(Task.id == task_id, Task.user_id == self.user_id)
        )
        return result.scalar_one_or_none()

    async def count_active_in_conversation(
        self, user_id: uuid.UUID, conversation_id: uuid.UUID
    ) -> int:
        return int(
            (
                await self.session.execute(
                    select(func.count())
                    .select_from(Task)
                    .where(
                        Task.user_id == user_id,
                        Task.conversation_id == conversation_id,
                        Task.deleted_at.is_(None),
                        Task.status.in_(CANCELLABLE_STATUSES),
                    )
                )
            ).scalar_one()
        )

    async def create_idempotent(
        self,
        *,
        user_id: uuid.UUID,
        objective: str,
        conversation_id: uuid.UUID | None,
        config: dict[str, object] | None,
        idempotency_key: str,
        idempotency_fingerprint: str,
    ) -> tuple[Task, bool]:
        """基于唯一约束的幂等创建。返回 (任务, 是否新建)。"""
        now = _now()
        task_id = uuid.uuid4()
        stmt = (
            pg_insert(Task)
            .values(
                id=task_id,
                user_id=user_id,
                objective=objective,
                conversation_id=conversation_id,
                config=config,
                idempotency_key=idempotency_key,
                idempotency_fingerprint=idempotency_fingerprint,
                status="pending",
                priority=0,
                total_tokens=0,
                total_cost=None,
                cost_status="unknown",
                version=0,
                created_at=now,
                updated_at=now,
            )
            .on_conflict_do_nothing(constraint="uk_tasks_user_idempotency")
            .returning(Task.id)
        )
        result = await self.session.execute(stmt)
        inserted = result.scalar_one_or_none()
        if inserted is not None:
            task = await self.session.get(Task, inserted)
            if task is None:  # pragma: no cover - 防御性分支
                raise RuntimeError("inserted task not visible")
            return task, True

        existing = await self.get_by_idempotency_key(user_id, idempotency_key)
        if existing is None:  # pragma: no cover - 并发删除等极端情况
            raise RuntimeError("idempotent task missing after conflict")
        return existing, False

    async def list_page(
        self,
        *,
        status: str | None,
        page: int,
        page_size: int,
    ) -> tuple[list[Task], int]:
        if self.user_id is None:
            raise RuntimeError("list_page requires a scoped user_id")
        conditions = [Task.user_id == self.user_id, Task.deleted_at.is_(None)]
        if status is not None:
            conditions.append(Task.status == status)
        total = int(
            (
                await self.session.execute(
                    select(func.count()).select_from(Task).where(*conditions)
                )
            ).scalar_one()
        )
        rows = (
            await self.session.execute(
                select(Task)
                .where(*conditions)
                .order_by(Task.created_at.desc(), Task.id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).scalars()
        return list(rows.all()), total

    async def count_executing(self, user_id: uuid.UUID) -> int:
        result = await self.session.execute(
            select(func.count())
            .select_from(Task)
            .where(
                Task.user_id == user_id,
                Task.deleted_at.is_(None),
                Task.status.in_(EXECUTING_STATUSES),
            )
        )
        return int(result.scalar_one())

    async def count_pending(self, user_id: uuid.UUID) -> int:
        """Pending tasks owned by one user (queued, not executing)."""
        result = await self.session.execute(
            select(func.count())
            .select_from(Task)
            .where(
                Task.user_id == user_id,
                Task.deleted_at.is_(None),
                Task.status == "pending",
            )
        )
        return int(result.scalar_one())

    async def count_global_pending(self) -> int:
        """All pending tasks across users; guarded by the global admission lock."""
        result = await self.session.execute(
            select(func.count())
            .select_from(Task)
            .where(Task.deleted_at.is_(None), Task.status == "pending")
        )
        return int(result.scalar_one())

    async def cancel_if_cancellable(self, task_id: uuid.UUID) -> Task | None:
        """仅允许 pending/running/waiting_approval 转为 cancelled。

        条件更新由数据库行锁串行化，重复或并发取消只有一个能成功；
        用户条件内置于 WHERE，无法操作他人任务。
        """
        if self.user_id is None:
            raise RuntimeError("cancel_if_cancellable requires a scoped user_id")
        result = await self.session.execute(
            update(Task)
            .where(
                Task.id == task_id,
                Task.user_id == self.user_id,
                Task.deleted_at.is_(None),
                Task.status.in_(CANCELLABLE_STATUSES),
            )
            .values(
                status="cancelled",
                version=Task.version + 1,
                completed_at=func.clock_timestamp(),
                updated_at=func.clock_timestamp(),
            )
        )
        if not cast(CursorResult[Any], result).rowcount:
            return None
        return await self.get_by_id(task_id)

    async def update_status_optimistic(
        self,
        task_id: uuid.UUID,
        *,
        new_status: str,
        expected_version: int,
    ) -> bool:
        """Conditional update; False means the row changed concurrently."""
        result = await self.session.execute(
            update(Task)
            .where(Task.id == task_id, Task.version == expected_version)
            .values(status=new_status, version=Task.version + 1)
        )
        return bool(cast(CursorResult[Any], result).rowcount)
