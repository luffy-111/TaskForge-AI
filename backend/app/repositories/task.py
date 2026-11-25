"""Task persistence with user isolation and optimistic locking."""

from __future__ import annotations

import uuid
from typing import Any, cast

from sqlalchemy import CursorResult, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.task import Task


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
    ) -> Task:
        task = Task(
            user_id=user_id,
            objective=objective,
            conversation_id=conversation_id,
            config=config,
            idempotency_key=idempotency_key,
            status="pending",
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
