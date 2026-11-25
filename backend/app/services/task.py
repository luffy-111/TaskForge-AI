"""任务业务逻辑：创建、查询、取消（不启动 Agent）。"""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    InvalidStateError,
    NotFoundError,
    TaskConcurrencyLimitError,
    ValidationAppError,
)
from app.models.task import Task
from app.repositories.conversation import ConversationRepository
from app.repositories.task import TaskRepository
from app.schemas.task import TaskCreate

MAX_EXECUTING_TASKS = 3
VALID_STATUSES = {
    "pending",
    "running",
    "waiting_approval",
    "completed",
    "failed",
    "cancelled",
}


class TaskService:
    def __init__(self, session: AsyncSession, user_id: uuid.UUID) -> None:
        self.session = session
        self.user_id = user_id
        self.tasks = TaskRepository(session, user_id)
        self.conversations = ConversationRepository(session, user_id)

    async def create(self, payload: TaskCreate, idempotency_key: str | None) -> tuple[Task, bool]:
        if payload.conversation_id is not None:
            conversation = await self.conversations.get_by_id(payload.conversation_id)
            if conversation is None:
                raise NotFoundError("Conversation not found")

        if await self.tasks.count_executing(self.user_id) >= MAX_EXECUTING_TASKS:
            raise TaskConcurrencyLimitError()

        config: dict[str, object] = dict(payload.config or {})
        if payload.attachment_ids:
            # 附件实体表在后续批次落地；此处仅保留请求中的引用，避免信息丢失。
            config["attachment_ids"] = [
                str(attachment_id) for attachment_id in payload.attachment_ids
            ]

        if idempotency_key:
            return await self.tasks.create_idempotent(
                user_id=self.user_id,
                objective=payload.objective,
                conversation_id=payload.conversation_id,
                config=config or None,
                idempotency_key=idempotency_key,
            )

        task = await self.tasks.create(
            user_id=self.user_id,
            objective=payload.objective,
            conversation_id=payload.conversation_id,
            config=config or None,
        )
        return task, True

    async def list_page(
        self, *, status: str | None, page: int, page_size: int
    ) -> tuple[list[Task], int]:
        if status is not None and status not in VALID_STATUSES:
            raise ValidationAppError(f"Invalid status: {status}")
        return await self.tasks.list_page(status=status, page=page, page_size=page_size)

    async def get(self, task_id: uuid.UUID) -> Task:
        task = await self.tasks.get_by_id(task_id)
        if task is None:
            raise NotFoundError("Task not found")
        return task

    async def cancel(self, task_id: uuid.UUID) -> Task:
        cancelled = await self.tasks.cancel_if_cancellable(task_id)
        if cancelled is not None:
            return cancelled
        # 未更新成功：区分不存在与状态不允许
        existing = await self.tasks.get_by_id(task_id)
        if existing is None:
            raise NotFoundError("Task not found")
        raise InvalidStateError("Task cannot be cancelled in its current state")
